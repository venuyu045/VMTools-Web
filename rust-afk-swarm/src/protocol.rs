//! MC 26.3（协议 777）帧传输层：真正 Cancel-Safe 增量状态机 + Zlib 压缩 + AES-128-CFB8 加密。
//!
//! 关键不变量：
//! `McStream::read_packet` 在 `tokio::select!` 中唯一的 `.await` 点是 `TcpStream::read`
//! （Tokio 保证 Cancel-Safe）。帧头 VarInt、帧体缓冲和解密器进度全部保存在 `&mut self` 中，
//! 即使被定时器/命令通道反复中途取消，也绝不会丢字节或破坏包边界与 AES-CFB8 流状态。

use std::io::{self, Read, Write};
use std::time::Duration;

use aes::Aes128;
use cipher::{generic_array::GenericArray, BlockDecryptMut, BlockEncryptMut, KeyIvInit};
use flate2::{read::ZlibDecoder, write::ZlibEncoder, Compression};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::time::timeout;

use crate::varint::{read_varint, write_varint};

type Aes128Cfb8Enc = cfb8::Encryptor<Aes128>;
type Aes128Cfb8Dec = cfb8::Decryptor<Aes128>;

/// MC 26.3（协议 777）关键数据包 ID（直接核对自 mineflayer-bots/mc-data-26.3/data/pc/26.3/protocol.json）。
pub mod pkt {
    // Handshaking -> Server
    pub const HS_SET_PROTOCOL: i32 = 0x00;

    // Login -> Client
    pub const LOGIN_DISCONNECT: i32 = 0x00;
    pub const LOGIN_ENCRYPTION_BEGIN: i32 = 0x01;
    pub const LOGIN_SUCCESS: i32 = 0x02;
    pub const LOGIN_COMPRESS: i32 = 0x03;

    // Login -> Server
    pub const LOGIN_START: i32 = 0x00;
    pub const LOGIN_ENCRYPTION_RESP: i32 = 0x01;
    pub const LOGIN_ACKNOWLEDGED: i32 = 0x03;

    // Configuration -> Client
    pub const CFG_COOKIE_REQUEST: i32 = 0x00;
    pub const CFG_DISCONNECT: i32 = 0x02;
    pub const CFG_FINISH_CONFIGURATION: i32 = 0x03;
    pub const CFG_KEEP_ALIVE: i32 = 0x04;
    pub const CFG_PING: i32 = 0x05;
    pub const CFG_SELECT_KNOWN_PACKS: i32 = 0x0f;

    // Configuration -> Server
    pub const CFG_SETTINGS: i32 = 0x00;
    pub const CFG_COOKIE_RESPONSE: i32 = 0x01;
    pub const CFG_FINISH_CONFIGURATION_ACK: i32 = 0x03;
    pub const CFG_KEEP_ALIVE_RESP: i32 = 0x04;
    pub const CFG_PONG: i32 = 0x05;
    pub const CFG_SELECT_KNOWN_PACKS_RESP: i32 = 0x07;

    // Play -> Client
    pub const PLAY_SPAWN_ENTITY: i32 = 0x01;
    pub const PLAY_BLOCK_CHANGE: i32 = 0x08;
    pub const PLAY_CHUNK_BATCH_FINISHED: i32 = 0x0b;
    pub const PLAY_CLOSE_WINDOW: i32 = 0x11;
    pub const PLAY_WINDOW_ITEMS: i32 = 0x12;
    pub const PLAY_SET_SLOT: i32 = 0x14;
    pub const PLAY_COOKIE_REQUEST: i32 = 0x15;
    pub const PLAY_CUSTOM_PAYLOAD: i32 = 0x18;
    pub const PLAY_KICK_DISCONNECT: i32 = 0x20;
    pub const PLAY_SYNC_ENTITY_POSITION: i32 = 0x23;
    pub const PLAY_UNLOAD_CHUNK: i32 = 0x26;
    pub const PLAY_GAME_STATE_CHANGE: i32 = 0x27;
    pub const PLAY_KEEP_ALIVE: i32 = 0x2d;
    pub const PLAY_MAP_CHUNK: i32 = 0x2e;
    pub const PLAY_LOGIN: i32 = 0x32;
    pub const PLAY_TRADE_LIST: i32 = 0x35;
    pub const PLAY_REL_ENTITY_MOVE: i32 = 0x36;
    pub const PLAY_ENTITY_MOVE_LOOK: i32 = 0x37;
    pub const PLAY_OPEN_WINDOW: i32 = 0x3c;
    pub const PLAY_PING: i32 = 0x3e;
    pub const PLAY_PING_RESPONSE: i32 = 0x3f;
    pub const PLAY_PLAYER_CHAT: i32 = 0x42;
    pub const PLAY_DEATH_COMBAT_EVENT: i32 = 0x45;
    pub const PLAY_PLAYER_REMOVE: i32 = 0x46;
    pub const PLAY_PLAYER_INFO: i32 = 0x47;
    pub const PLAY_POSITION: i32 = 0x49;
    pub const PLAY_ENTITY_DESTROY: i32 = 0x4e;
    pub const PLAY_RESPAWN: i32 = 0x54;
    pub const PLAY_MULTI_BLOCK_CHANGE: i32 = 0x56;
    pub const PLAY_UPDATE_HEALTH: i32 = 0x6a;
    pub const PLAY_HELD_ITEM_SLOT: i32 = 0x6b;
    pub const PLAY_SET_PASSENGERS: i32 = 0x6d;
    pub const PLAY_UPDATE_TIME: i32 = 0x73;
    pub const PLAY_START_CONFIGURATION: i32 = 0x78;
    pub const PLAY_SYSTEM_CHAT: i32 = 0x7c;
    pub const PLAY_ENTITY_TELEPORT: i32 = 0x80;

    // Play -> Server
    pub const PLAY_TELEPORT_CONFIRM: i32 = 0x00;
    pub const PLAY_ATTACK: i32 = 0x01;
    pub const PLAY_CHAT_COMMAND: i32 = 0x07;
    pub const PLAY_CHAT_MESSAGE: i32 = 0x09;
    pub const PLAY_CHUNK_BATCH_RECEIVED: i32 = 0x0b;
    pub const PLAY_CLIENT_COMMAND: i32 = 0x0c;
    /// MC 26.3 玩家每 tick 结束包（空包体，严格服要求两个移动包之间必须间隔 tick_end）
    pub const PLAY_TICK_END: i32 = 0x0d;
    pub const PLAY_SETTINGS: i32 = 0x0e;
    pub const PLAY_CONFIGURATION_ACK: i32 = 0x10;
    pub const PLAY_WINDOW_CLICK: i32 = 0x12;
    pub const PLAY_CLOSE_WINDOW_CS: i32 = 0x13;
    pub const PLAY_COOKIE_RESPONSE: i32 = 0x15;
    pub const PLAY_CUSTOM_PAYLOAD_CS: i32 = 0x16;
    pub const PLAY_USE_ENTITY: i32 = 0x1a;
    pub const PLAY_KEEP_ALIVE_RESP: i32 = 0x1c;
    pub const PLAY_POSITION_MOVE: i32 = 0x1e;
    pub const PLAY_POSITION_LOOK: i32 = 0x1f;
    pub const PLAY_LOOK: i32 = 0x20;
    pub const PLAY_FLYING: i32 = 0x21;
    pub const PLAY_PING_REQUEST: i32 = 0x26;
    pub const PLAY_BLOCK_DIG: i32 = 0x29;
    pub const PLAY_ENTITY_ACTION: i32 = 0x2a;
    pub const PLAY_PLAYER_INPUT: i32 = 0x2b;
    pub const PLAY_PLAYER_LOADED: i32 = 0x2c;
    pub const PLAY_PONG: i32 = 0x2d;
    pub const PLAY_PUNCH: i32 = 0x2e;
    pub const PLAY_SELECT_TRADE: i32 = 0x34;
    pub const PLAY_HELD_ITEM_SLOT_CS: i32 = 0x36;
    pub const PLAY_BLOCK_PLACE: i32 = 0x42;
    pub const PLAY_USE_ITEM: i32 = 0x43;
}

/// 单个连接最大允许解压包体积（4MB），防止异常包或 Zip Bomb 把极简挂机进程撑爆。
const MAX_PACKET_SIZE: usize = 4 * 1024 * 1024;
/// 帧缓冲超过该阈值后立即缩容，守住极简常驻内存。
const FRAME_BUF_SHRINK_THRESHOLD: usize = 64 * 1024;
const FRAME_BUF_SHRINK_TARGET: usize = 16 * 1024;
/// 写超时，防发送缓冲拥塞永久挂死。
const WRITE_TIMEOUT: Duration = Duration::from_secs(15);
/// 内部 TCP 读缓冲大小，显著减少 read 系统调用。
const RX_BUF_CAP: usize = 4096;

/// 增量读帧状态机（跨 `select!` 取消 100% 保持进度）。
enum FrameReadState {
    Header { num_read: u32, value: i32 },
    Body { frame_len: usize, written: usize },
}

pub struct McStream {
    stream: TcpStream,
    enc: Option<Aes128Cfb8Enc>,
    dec: Option<Aes128Cfb8Dec>,
    compression_threshold: Option<usize>,
    read_buf: Vec<u8>,
    frame_state: FrameReadState,
    rx_buf: Box<[u8; RX_BUF_CAP]>,
    rx_pos: usize,
    rx_len: usize,
}

impl McStream {
    pub fn new(stream: TcpStream) -> Self {
        let _ = stream.set_nodelay(true);
        Self {
            stream,
            enc: None,
            dec: None,
            compression_threshold: None,
            read_buf: Vec::with_capacity(4096),
            frame_state: FrameReadState::Header {
                num_read: 0,
                value: 0,
            },
            rx_buf: Box::new([0u8; RX_BUF_CAP]),
            rx_pos: 0,
            rx_len: 0,
        }
    }

    pub fn enable_encryption(&mut self, shared_secret: &[u8; 16]) {
        self.enc = Some(
            Aes128Cfb8Enc::new_from_slices(shared_secret, shared_secret).expect("AES-128 key/iv"),
        );
        self.dec = Some(
            Aes128Cfb8Dec::new_from_slices(shared_secret, shared_secret).expect("AES-128 key/iv"),
        );
        // 若服务器在启用加密前已顺带预发了密文字节到读缓冲，必须按流顺序立即解密未消费部分
        if self.rx_pos < self.rx_len {
            let pos = self.rx_pos;
            let len = self.rx_len;
            if let Some(dec) = self.dec.as_mut() {
                for b in &mut self.rx_buf[pos..len] {
                    dec.decrypt_block_mut(GenericArray::from_mut_slice(std::slice::from_mut(b)));
                }
            }
        }
    }

    pub fn set_compression(&mut self, threshold: i32) {
        if threshold >= 0 {
            self.compression_threshold = Some(threshold as usize);
        } else {
            self.compression_threshold = None;
        }
    }

    fn encrypt_in_place(&mut self, data: &mut [u8]) {
        if let Some(enc) = self.enc.as_mut() {
            for b in data.iter_mut() {
                enc.encrypt_block_mut(GenericArray::from_mut_slice(std::slice::from_mut(b)));
            }
        }
    }

    fn maybe_shrink_read_buf(&mut self) {
        if self.read_buf.capacity() > FRAME_BUF_SHRINK_THRESHOLD {
            self.read_buf.clear();
            self.read_buf.shrink_to(FRAME_BUF_SHRINK_TARGET);
        }
    }

    /// 同步推进 `frame_state`；若当前 `rx_buf` 数据充足并凑满完整帧则直接返回 `Some(Ok((pid, payload)))`。
    fn try_advance_frame<F>(&mut self, is_wanted: &F) -> Option<io::Result<(i32, Vec<u8>)>>
    where
        F: Fn(i32) -> bool,
    {
        loop {
            match self.frame_state {
                FrameReadState::Header {
                    mut num_read,
                    mut value,
                } => {
                    if self.rx_pos >= self.rx_len {
                        return None;
                    }
                    let byte = self.rx_buf[self.rx_pos];
                    self.rx_pos += 1;
                    if num_read == 4 && (byte & 0x80) != 0 {
                        return Some(Err(io::Error::new(
                            io::ErrorKind::InvalidData,
                            "frame VarInt too big",
                        )));
                    }
                    value |= ((byte & 0x7f) as i32) << (7 * num_read);
                    num_read += 1;
                    if (byte & 0x80) == 0 {
                        if value <= 0 || (value as usize) > MAX_PACKET_SIZE + 64 {
                            return Some(Err(io::Error::new(
                                io::ErrorKind::InvalidData,
                                format!("invalid frame length {value}"),
                            )));
                        }
                        let frame_len = value as usize;
                        self.read_buf.clear();
                        self.read_buf.resize(frame_len, 0);
                        self.frame_state = FrameReadState::Body {
                            frame_len,
                            written: 0,
                        };
                    } else {
                        self.frame_state = FrameReadState::Header { num_read, value };
                    }
                }
                FrameReadState::Body {
                    frame_len,
                    mut written,
                } => {
                    let avail = self.rx_len - self.rx_pos;
                    if avail == 0 {
                        return None;
                    }
                    let take = avail.min(frame_len - written);
                    self.read_buf[written..written + take]
                        .copy_from_slice(&self.rx_buf[self.rx_pos..self.rx_pos + take]);
                    self.rx_pos += take;
                    written += take;
                    if written < frame_len {
                        self.frame_state = FrameReadState::Body { frame_len, written };
                        return None;
                    }
                    // 已凑满完整帧：重置状态机后再解析，随后按需缩容
                    self.frame_state = FrameReadState::Header {
                        num_read: 0,
                        value: 0,
                    };
                    let parsed = self.decode_completed_frame(frame_len, is_wanted);
                    self.maybe_shrink_read_buf();
                    return Some(parsed);
                }
            }
        }
    }

    fn decode_completed_frame<F>(&self, frame_len: usize, is_wanted: &F) -> io::Result<(i32, Vec<u8>)>
    where
        F: Fn(i32) -> bool,
    {
        let packet_bytes: &[u8] = if self.compression_threshold.is_some() {
            let mut c = 0usize;
            let data_len = read_varint(&self.read_buf, &mut c).map_err(|e| {
                io::Error::new(e.kind(), format!("{e} (frame_len={frame_len} data_len_hdr)"))
            })?;
            if data_len < 0 || (data_len as usize) > MAX_PACKET_SIZE {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("invalid uncompressed len {data_len} (frame_len={frame_len})"),
                ));
            }
            if data_len == 0 {
                &self.read_buf[c..]
            } else {
                let mut decoder = ZlibDecoder::new(&self.read_buf[c..]);
                let mut head = [0u8; 5];
                let mut n_head = 0usize;
                while n_head < 5 {
                    match decoder.read(&mut head[n_head..n_head + 1]) {
                        Ok(0) => break,
                        Ok(k) => n_head += k,
                        Err(e) => return Err(e),
                    }
                    if (head[n_head - 1] & 0x80) == 0 {
                        break;
                    }
                }
                let mut ic = 0usize;
                let pid = read_varint(&head[..n_head], &mut ic).map_err(|e| {
                    io::Error::new(e.kind(), format!("{e} (frame_len={frame_len} data_len={data_len} pid_hdr)"))
                })?;
                if !is_wanted(pid) {
                    // 核心极致省内存：区块/实体/粒子等无用大包零正文解压、零内存分配直接丢弃
                    return Ok((pid, Vec::new()));
                }
                let expected_body = (data_len as usize).saturating_sub(n_head);
                let mut body = Vec::with_capacity(expected_body.min(65536));
                // 限制解压上限比预期多 1 字节，用于检测恶意/损坏压缩炸弹
                let limit = (expected_body as u64).min(MAX_PACKET_SIZE as u64) + 1;
                decoder.take(limit).read_to_end(&mut body)?;
                if body.len() > MAX_PACKET_SIZE || body.len() > expected_body {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        format!("zlib payload exceeds declared length (pid=0x{pid:x} expected={expected_body} got={})", body.len()),
                    ));
                }
                return Ok((pid, body));
            }
        } else {
            &self.read_buf
        };

        let mut c = 0usize;
        let pid = read_varint(packet_bytes, &mut c).map_err(|e| {
            io::Error::new(e.kind(), format!("{e} (frame_len={frame_len} raw_pid)"))
        })?;
        if !is_wanted(pid) {
            return Ok((pid, Vec::new()));
        }
        Ok((pid, packet_bytes[c..].to_vec()))
    }

    /// 读取一个完整的协议包，返回 `(packet_id, payload_bytes)`。
    ///
    /// **Cancel-Safe**：唯一 `.await` 点为 `TcpStream::read`，可在 `tokio::select!` 中安全与定时器/命令并发。
    pub async fn read_packet<F>(&mut self, is_wanted: F) -> io::Result<(i32, Vec<u8>)>
    where
        F: Fn(i32) -> bool,
    {
        loop {
            if let Some(res) = self.try_advance_frame(&is_wanted) {
                return res;
            }
            let n = self.stream.read(&mut self.rx_buf[..]).await?;
            if n == 0 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "TCP EOF"));
            }
            if let Some(dec) = self.dec.as_mut() {
                for b in &mut self.rx_buf[..n] {
                    dec.decrypt_block_mut(GenericArray::from_mut_slice(std::slice::from_mut(b)));
                }
            }
            self.rx_pos = 0;
            self.rx_len = n;
        }
    }

    /// 发送一个数据包（自动处理压缩与 AES-128-CFB8 加密，带写超时）。
    pub async fn send_packet(&mut self, packet_id: i32, payload: &[u8]) -> io::Result<()> {
        let mut inner = Vec::with_capacity(5 + payload.len());
        write_varint(packet_id, &mut inner);
        inner.extend_from_slice(payload);

        let mut body = Vec::with_capacity(inner.len() + 8);
        if let Some(threshold) = self.compression_threshold {
            if inner.len() >= threshold {
                write_varint(inner.len() as i32, &mut body);
                let mut encoder = ZlibEncoder::new(Vec::new(), Compression::fast());
                encoder.write_all(&inner)?;
                body.extend_from_slice(&encoder.finish()?);
            } else {
                write_varint(0, &mut body);
                body.extend_from_slice(&inner);
            }
        } else {
            body = inner;
        }

        let mut frame = Vec::with_capacity(5 + body.len());
        write_varint(body.len() as i32, &mut frame);
        frame.extend_from_slice(&body);
        self.encrypt_in_place(&mut frame);

        timeout(WRITE_TIMEOUT, async {
            self.stream.write_all(&frame).await?;
            self.stream.flush().await
        })
        .await
        .map_err(|_| io::Error::new(io::ErrorKind::TimedOut, "发送协议包超时 (15s)"))?
    }
}

/// 登录阶段需要解析的包 ID。
#[inline]
pub fn want_login_packet(pid: i32) -> bool {
    matches!(
        pid,
        pkt::LOGIN_DISCONNECT | pkt::LOGIN_ENCRYPTION_BEGIN | pkt::LOGIN_SUCCESS | pkt::LOGIN_COMPRESS
    )
}

/// Configuration 阶段需要解析的包 ID。
#[inline]
pub fn want_config_packet(pid: i32) -> bool {
    matches!(
        pid,
        pkt::CFG_COOKIE_REQUEST
            | pkt::CFG_DISCONNECT
            | pkt::CFG_FINISH_CONFIGURATION
            | pkt::CFG_KEEP_ALIVE
            | pkt::CFG_PING
            | pkt::CFG_SELECT_KNOWN_PACKS
    )
}

/// Play 阶段需要解析的包 ID（按需启用世界区块解码：挂机模式零正文解压丢弃）。
#[inline]
pub fn want_play_packet_with_world(pid: i32, include_world: bool) -> bool {
    if include_world
        && matches!(
            pid,
            pkt::PLAY_MAP_CHUNK
                | pkt::PLAY_BLOCK_CHANGE
                | pkt::PLAY_MULTI_BLOCK_CHANGE
                | pkt::PLAY_UNLOAD_CHUNK
                | pkt::PLAY_CHUNK_BATCH_FINISHED
        )
    {
        return true;
    }
    want_play_packet(pid)
}

/// Play 阶段基础需要解析的包 ID（区块/光照/粒子/声音等大包仍零正文解压丢弃）。
#[inline]
pub fn want_play_packet(pid: i32) -> bool {
    matches!(
        pid,
        pkt::PLAY_SPAWN_ENTITY
            | pkt::PLAY_CLOSE_WINDOW
            | pkt::PLAY_WINDOW_ITEMS
            | pkt::PLAY_SET_SLOT
            | pkt::PLAY_OPEN_WINDOW
            | pkt::PLAY_TRADE_LIST
            | pkt::PLAY_COOKIE_REQUEST
            | pkt::PLAY_CUSTOM_PAYLOAD
            | pkt::PLAY_KICK_DISCONNECT
            | pkt::PLAY_SYNC_ENTITY_POSITION
            | pkt::PLAY_GAME_STATE_CHANGE
            | pkt::PLAY_KEEP_ALIVE
            | pkt::PLAY_LOGIN
            | pkt::PLAY_REL_ENTITY_MOVE
            | pkt::PLAY_ENTITY_MOVE_LOOK
            | pkt::PLAY_PING
            | pkt::PLAY_PING_RESPONSE
            | pkt::PLAY_PLAYER_CHAT
            | pkt::PLAY_PLAYER_INFO
            | pkt::PLAY_PLAYER_REMOVE
            | pkt::PLAY_DEATH_COMBAT_EVENT
            | pkt::PLAY_POSITION
            | pkt::PLAY_ENTITY_DESTROY
            | pkt::PLAY_RESPAWN
            | pkt::PLAY_UPDATE_HEALTH
            | pkt::PLAY_HELD_ITEM_SLOT
            | pkt::PLAY_SET_PASSENGERS
            | pkt::PLAY_UPDATE_TIME
            | pkt::PLAY_START_CONFIGURATION
            | pkt::PLAY_SYSTEM_CHAT
            | pkt::PLAY_ENTITY_TELEPORT
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;

    #[tokio::test]
    async fn test_mc_stream_compressed_and_encrypted_roundtrip() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server = tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            let mut s = McStream::new(sock);
            s.set_compression(16);
            let key = [0x42u8; 16];
            s.enable_encryption(&key);
            let (pid, payload) = s.read_packet(|_| true).await.unwrap();
            assert_eq!(pid, 0x07);
            assert_eq!(payload, vec![b'a'; 128]);
            s.send_packet(0x7c, &payload).await.unwrap();
        });

        let sock = TcpStream::connect(addr).await.unwrap();
        let mut c = McStream::new(sock);
        c.set_compression(16);
        let key = [0x42u8; 16];
        c.enable_encryption(&key);
        c.send_packet(0x07, &vec![b'a'; 128]).await.unwrap();
        let (pid, data) = c.read_packet(|_| true).await.unwrap();
        assert_eq!(pid, 0x7c);
        assert_eq!(data, vec![b'a'; 128]);
        server.await.unwrap();
    }

    #[tokio::test]
    async fn test_mc_stream_cancel_safe_under_fragmented_select() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let key = [0x5au8; 16];

        let expected: Vec<(i32, Vec<u8>)> = (0..25)
            .map(|i| {
                let len = 50 + (i * 197) % 1400;
                let data: Vec<u8> = (0..len).map(|j| ((i * 31 + j) & 0xff) as u8).collect();
                (0x7c, data)
            })
            .collect();
        let expected_srv = expected.clone();

        let server = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut enc = Aes128Cfb8Enc::new_from_slices(&key, &key).unwrap();
            let mut wire = Vec::new();
            for (pid, payload) in expected_srv {
                let mut inner = Vec::new();
                write_varint(pid, &mut inner);
                inner.extend_from_slice(&payload);
                let mut body = Vec::new();
                write_varint(inner.len() as i32, &mut body);
                let mut ze = ZlibEncoder::new(Vec::new(), Compression::fast());
                ze.write_all(&inner).unwrap();
                body.extend_from_slice(&ze.finish().unwrap());
                let mut frame = Vec::new();
                write_varint(body.len() as i32, &mut frame);
                frame.extend_from_slice(&body);
                for b in frame.iter_mut() {
                    enc.encrypt_block_mut(GenericArray::from_mut_slice(std::slice::from_mut(b)));
                }
                wire.extend_from_slice(&frame);
            }
            // 故意按极小碎片（7 字节/片、1ms 间隔）发送，强行触发大量 select! 中途取消
            for chunk in wire.chunks(7) {
                sock.write_all(chunk).await.unwrap();
                tokio::time::sleep(Duration::from_millis(1)).await;
            }
        });

        let sock = TcpStream::connect(addr).await.unwrap();
        let mut c = McStream::new(sock);
        c.set_compression(16);
        c.enable_encryption(&key);

        let mut tick = tokio::time::interval(Duration::from_millis(1));
        let mut got = Vec::new();
        let mut cancellations = 0usize;
        while got.len() < expected.len() {
            tokio::select! {
                res = c.read_packet(|_| true) => {
                    got.push(res.expect("cancel-safe read must never corrupt stream"));
                }
                _ = tick.tick() => {
                    cancellations += 1;
                }
            }
        }
        assert!(cancellations > 5, "should have cancelled read_packet multiple times");
        assert_eq!(got, expected);
        server.await.unwrap();
    }

    #[tokio::test]
    async fn test_mc_stream_rejects_zip_bomb_mismatch() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut raw = Vec::new();
            write_varint(0x7c, &mut raw);
            raw.extend_from_slice(&[b'x'; 63]);
            let mut enc = ZlibEncoder::new(Vec::new(), Compression::fast());
            enc.write_all(&raw).unwrap();
            let compressed = enc.finish().unwrap();

            let mut body = Vec::new();
            write_varint(4, &mut body); // 恶意虚报只有 4 字节
            body.extend_from_slice(&compressed);

            let mut frame = Vec::new();
            write_varint(body.len() as i32, &mut frame);
            frame.extend_from_slice(&body);
            sock.write_all(&frame).await.unwrap();
        });

        let sock = TcpStream::connect(addr).await.unwrap();
        let mut c = McStream::new(sock);
        c.set_compression(0);
        let res = c.read_packet(|_| true).await;
        assert!(res.is_err());
        server.await.unwrap();
    }

    #[test]
    fn test_read_buf_shrink_after_large_packet() {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        rt.block_on(async {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let sock = TcpStream::connect(addr).await.unwrap();
            let mut s = McStream::new(sock);
            s.read_buf.resize(128 * 1024, 0);
            s.maybe_shrink_read_buf();
            assert!(s.read_buf.capacity() <= FRAME_BUF_SHRINK_TARGET);
        });
    }
}
