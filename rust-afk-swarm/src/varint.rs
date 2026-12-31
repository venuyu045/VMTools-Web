//! VarInt / VarLong / MC String / UUID 编解码，以及 CESU-8（Modified UTF-8）无损兼容还原。

use std::io;

/// 检查切片从 `cursor` 起是否至少还有 `len` 字节（防整数溢出）。
#[inline]
fn ensure_remaining(buf: &[u8], cursor: usize, len: usize) -> io::Result<()> {
    if buf.len().saturating_sub(cursor) < len {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "buffer EOF"));
    }
    Ok(())
}

/// 读取标准 Minecraft VarInt（最多 5 字节，严格校验终止位）。
pub fn read_varint(buf: &[u8], cursor: &mut usize) -> io::Result<i32> {
    let mut num_read = 0u32;
    let mut result = 0i32;
    loop {
        if *cursor >= buf.len() {
            return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "VarInt EOF"));
        }
        let byte = buf[*cursor];
        *cursor += 1;
        if num_read == 4 && (byte & 0x80) != 0 {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "VarInt too big"));
        }
        let value = (byte & 0x7f) as i32;
        result |= value << (7 * num_read);
        num_read += 1;
        if (byte & 0x80) == 0 {
            break;
        }
    }
    Ok(result)
}

/// 写入标准 Minecraft VarInt。
pub fn write_varint(value: i32, out: &mut Vec<u8>) {
    let mut u = value as u32;
    loop {
        let mut temp = (u & 0x7f) as u8;
        u >>= 7;
        if u != 0 {
            temp |= 0x80;
        }
        out.push(temp);
        if u == 0 {
            break;
        }
    }
}

/// 检测字节流是否包含 CESU-8 代理对（ED A0..BF）或 Java Modified UTF-8 空字符（C0 80）。
fn has_cesu8_or_modified_null(bytes: &[u8]) -> bool {
    if bytes.len() < 2 {
        return false;
    }
    for i in 0..(bytes.len() - 1) {
        let b0 = bytes[i];
        if b0 == 0xed && (0xa0..=0xbf).contains(&bytes[i + 1]) {
            return true;
        }
        if b0 == 0xc0 && bytes[i + 1] == 0x80 {
            return true;
        }
    }
    false
}

/// 安全解码 UTF-8 / CESU-8（Java Modified UTF-8）字节切片，无损还原 6 字节代理对 emoji（如 📣）。
pub fn decode_utf8_or_cesu8(bytes: &[u8]) -> String {
    if !has_cesu8_or_modified_null(bytes) {
        return String::from_utf8_lossy(bytes).into_owned();
    }

    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let b0 = bytes[i];
        // Modified UTF-8 NUL: C0 80 -> 00
        if b0 == 0xc0 && i + 1 < bytes.len() && bytes[i + 1] == 0x80 {
            out.push(0x00);
            i += 2;
            continue;
        }
        // CESU-8 高/低代理对（6 字节）：ED (A0..AF) (80..BF) ED (B0..BF) (80..BF)
        if b0 == 0xed
            && i + 5 < bytes.len()
            && (0xa0..=0xaf).contains(&bytes[i + 1])
            && (bytes[i + 2] & 0xc0) == 0x80
            && bytes[i + 3] == 0xed
            && (0xb0..=0xbf).contains(&bytes[i + 4])
            && (bytes[i + 5] & 0xc0) == 0x80
        {
            let high = (((b0 & 0x0f) as u32) << 12)
                | (((bytes[i + 1] & 0x3f) as u32) << 6)
                | ((bytes[i + 2] & 0x3f) as u32);
            let low = (((bytes[i + 3] & 0x0f) as u32) << 12)
                | (((bytes[i + 4] & 0x3f) as u32) << 6)
                | ((bytes[i + 5] & 0x3f) as u32);
            let cp = 0x10000 + (((high - 0xd800) << 10) | (low - 0xdc00));
            out.push(0xf0 | ((cp >> 18) as u8));
            out.push(0x80 | (((cp >> 12) & 0x3f) as u8));
            out.push(0x80 | (((cp >> 6) & 0x3f) as u8));
            out.push(0x80 | ((cp & 0x3f) as u8));
            i += 6;
            continue;
        }
        out.push(b0);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// 将连续出现 >= min_run 个 U+FFFD（）折叠为 `[?×N]`。
pub fn fold_replacement_chars(text: &str, min_run: usize) -> String {
    if !text.contains('\u{FFFD}') {
        return text.to_string();
    }
    let threshold = min_run.max(2);
    let mut out = String::with_capacity(text.len());
    let mut run = 0usize;
    for ch in text.chars() {
        if ch == '\u{FFFD}' {
            run += 1;
        } else {
            if run >= threshold {
                out.push_str(&format!("[?×{run}]"));
            } else {
                for _ in 0..run {
                    out.push('\u{FFFD}');
                }
            }
            run = 0;
            out.push(ch);
        }
    }
    if run >= threshold {
        out.push_str(&format!("[?×{run}]"));
    } else {
        for _ in 0..run {
            out.push('\u{FFFD}');
        }
    }
    out
}

pub fn read_string(buf: &[u8], cursor: &mut usize) -> io::Result<String> {
    let len = read_varint(buf, cursor)?;
    if len < 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "Negative string length"));
    }
    let len = len as usize;
    ensure_remaining(buf, *cursor, len)?;
    let s = decode_utf8_or_cesu8(&buf[*cursor..*cursor + len]);
    *cursor += len;
    Ok(s)
}

pub fn write_string(s: &str, out: &mut Vec<u8>) {
    let bytes = s.as_bytes();
    write_varint(bytes.len() as i32, out);
    out.extend_from_slice(bytes);
}

pub fn read_bytes_len(buf: &[u8], cursor: &mut usize, len: usize) -> io::Result<Vec<u8>> {
    ensure_remaining(buf, *cursor, len)?;
    let data = buf[*cursor..*cursor + len].to_vec();
    *cursor += len;
    Ok(data)
}

pub fn read_varint_bytes(buf: &[u8], cursor: &mut usize) -> io::Result<Vec<u8>> {
    let len = read_varint(buf, cursor)?;
    if len < 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "Negative byte array length"));
    }
    read_bytes_len(buf, cursor, len as usize)
}

pub fn write_varint_bytes(data: &[u8], out: &mut Vec<u8>) {
    write_varint(data.len() as i32, out);
    out.extend_from_slice(data);
}

pub fn read_uuid(buf: &[u8], cursor: &mut usize) -> io::Result<[u8; 16]> {
    ensure_remaining(buf, *cursor, 16)?;
    let mut arr = [0u8; 16];
    arr.copy_from_slice(&buf[*cursor..*cursor + 16]);
    *cursor += 16;
    Ok(arr)
}

pub fn read_bool(buf: &[u8], cursor: &mut usize) -> io::Result<bool> {
    ensure_remaining(buf, *cursor, 1)?;
    let v = buf[*cursor] != 0;
    *cursor += 1;
    Ok(v)
}

pub fn read_i8(buf: &[u8], cursor: &mut usize) -> io::Result<i8> {
    ensure_remaining(buf, *cursor, 1)?;
    let v = buf[*cursor] as i8;
    *cursor += 1;
    Ok(v)
}

pub fn read_i16(buf: &[u8], cursor: &mut usize) -> io::Result<i16> {
    ensure_remaining(buf, *cursor, 2)?;
    let v = i16::from_be_bytes([buf[*cursor], buf[*cursor + 1]]);
    *cursor += 2;
    Ok(v)
}

pub fn read_i32(buf: &[u8], cursor: &mut usize) -> io::Result<i32> {
    ensure_remaining(buf, *cursor, 4)?;
    let v = i32::from_be_bytes([buf[*cursor], buf[*cursor + 1], buf[*cursor + 2], buf[*cursor + 3]]);
    *cursor += 4;
    Ok(v)
}

pub fn read_i64(buf: &[u8], cursor: &mut usize) -> io::Result<i64> {
    ensure_remaining(buf, *cursor, 8)?;
    let mut b = [0u8; 8];
    b.copy_from_slice(&buf[*cursor..*cursor + 8]);
    *cursor += 8;
    Ok(i64::from_be_bytes(b))
}

pub fn read_f32(buf: &[u8], cursor: &mut usize) -> io::Result<f32> {
    ensure_remaining(buf, *cursor, 4)?;
    let mut b = [0u8; 4];
    b.copy_from_slice(&buf[*cursor..*cursor + 4]);
    *cursor += 4;
    Ok(f32::from_be_bytes(b))
}

pub fn read_f64(buf: &[u8], cursor: &mut usize) -> io::Result<f64> {
    ensure_remaining(buf, *cursor, 8)?;
    let mut b = [0u8; 8];
    b.copy_from_slice(&buf[*cursor..*cursor + 8]);
    *cursor += 8;
    Ok(f64::from_be_bytes(b))
}

pub fn read_u32(buf: &[u8], cursor: &mut usize) -> io::Result<u32> {
    ensure_remaining(buf, *cursor, 4)?;
    let mut b = [0u8; 4];
    b.copy_from_slice(&buf[*cursor..*cursor + 4]);
    *cursor += 4;
    Ok(u32::from_be_bytes(b))
}

pub fn read_u8(buf: &[u8], cursor: &mut usize) -> io::Result<u8> {
    ensure_remaining(buf, *cursor, 1)?;
    let v = buf[*cursor];
    *cursor += 1;
    Ok(v)
}

pub fn read_u16(buf: &[u8], cursor: &mut usize) -> io::Result<u16> {
    ensure_remaining(buf, *cursor, 2)?;
    let mut b = [0u8; 2];
    b.copy_from_slice(&buf[*cursor..*cursor + 2]);
    *cursor += 2;
    Ok(u16::from_be_bytes(b))
}

pub fn read_u64(buf: &[u8], cursor: &mut usize) -> io::Result<u64> {
    ensure_remaining(buf, *cursor, 8)?;
    let mut b = [0u8; 8];
    b.copy_from_slice(&buf[*cursor..*cursor + 8]);
    *cursor += 8;
    Ok(u64::from_be_bytes(b))
}

pub fn write_bool(v: bool, out: &mut Vec<u8>) {
    out.push(if v { 1 } else { 0 });
}

pub fn write_u8(v: u8, out: &mut Vec<u8>) {
    out.push(v);
}

pub fn write_i8(v: i8, out: &mut Vec<u8>) {
    out.push(v as u8);
}

pub fn write_i16(v: i16, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_be_bytes());
}

pub fn write_i32(v: i32, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_be_bytes());
}

pub fn write_i64(v: i64, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_be_bytes());
}

pub fn write_f32(v: f32, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_be_bytes());
}

pub fn write_f64(v: f64, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_be_bytes());
}

/// MC 1.14+（含 26.3 / 协议 777）BlockPos 位打包编码：x(26) | z(26) | y(12)。
pub fn pack_block_pos(x: i32, y: i32, z: i32) -> i64 {
    (((x as i64) & 0x3FF_FFFF) << 38)
        | (((z as i64) & 0x3FF_FFFF) << 12)
        | ((y as i64) & 0xFFF)
}

/// 解包 MC 1.14+（含 26.3 / 协议 777）BlockPos 为有符号 (x, y, z)。
pub fn unpack_block_pos(val: i64) -> (i32, i32, i32) {
    let x = (val >> 38) as i32;
    let y = ((val << 52) >> 52) as i32;
    let z = ((val << 26) >> 38) as i32;
    (x, y, z)
}

pub fn write_block_pos(x: i32, y: i32, z: i32, out: &mut Vec<u8>) {
    write_i64(pack_block_pos(x, y, z), out);
}

pub fn read_block_pos(buf: &[u8], cursor: &mut usize) -> io::Result<(i32, i32, i32)> {
    let raw = read_i64(buf, cursor)?;
    Ok(unpack_block_pos(raw))
}

/// 生成严格对齐 Java `UUID.nameUUIDFromBytes("OfflinePlayer:" + username)` 的离线模式 UUID。
pub fn offline_player_uuid(username: &str) -> uuid::Uuid {
    use md5::{Digest, Md5};
    let input = format!("OfflinePlayer:{username}");
    let mut hash: [u8; 16] = Md5::digest(input.as_bytes()).into();
    // 设置 UUID version = 3 (MD5) 和 variant = RFC 4122 (10xx)
    hash[6] = (hash[6] & 0x0f) | 0x30;
    hash[8] = (hash[8] & 0x3f) | 0x80;
    uuid::Uuid::from_bytes(hash)
}

/// 剥离 §x 格式码（用于自动挂机响应关键词匹配）。
pub fn strip_mc_format(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '§' {
            let _ = chars.next();
        } else {
            out.push(c);
        }
    }
    out
}

/// 清理出站聊天/命令中的换行与控制字符（防止服务端以非法字符踢线）。
pub fn sanitize_outbound_text(text: &str, max_chars: usize) -> String {
    text.chars()
        .filter(|c| !c.is_control() && *c != '§')
        .take(max_chars)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_varint_roundtrip() {
        for v in [0, 1, 127, 128, 255, 777, 16384, i32::MAX, i32::MIN, -1] {
            let mut buf = Vec::new();
            write_varint(v, &mut buf);
            let mut c = 0;
            assert_eq!(read_varint(&buf, &mut c).unwrap(), v);
            assert_eq!(c, buf.len());
        }
    }

    #[test]
    fn test_varint_rejects_six_bytes() {
        let bad = [0x80, 0x80, 0x80, 0x80, 0x80, 0x01];
        let mut c = 0;
        assert!(read_varint(&bad, &mut c).is_err());
    }

    #[test]
    fn test_read_string_negative_and_overflow() {
        let mut neg = Vec::new();
        write_varint(-5, &mut neg);
        let mut c = 0;
        assert!(read_string(&neg, &mut c).is_err());

        let mut huge = Vec::new();
        write_varint(i32::MAX, &mut huge);
        let mut c = usize::MAX - 2;
        assert!(read_string(&huge, &mut c).is_err());
    }

    #[test]
    fn test_cesu8_restore_and_modified_null() {
        let mut raw = Vec::new();
        raw.extend_from_slice("出大事了！".as_bytes());
        raw.extend_from_slice(&[0xed, 0xa0, 0xbd, 0xed, 0xb3, 0xa3]); // 📣
        raw.extend_from_slice(&[0xed, 0xa0, 0xbd, 0xed, 0xb3, 0xa3]); // 📣
        raw.extend_from_slice(&[0xc0, 0x80]); // Modified NUL
        raw.extend_from_slice("别睡了！".as_bytes());
        assert_eq!(decode_utf8_or_cesu8(&raw), "出大事了！📣📣\0别睡了！");
    }

    #[test]
    fn test_cesu8_unpaired_surrogate_no_panic() {
        let bad = [0xed, 0xa0, 0xbd, b'x'];
        let s = decode_utf8_or_cesu8(&bad);
        assert!(s.ends_with('x'));
    }

    #[test]
    fn test_fold_replacement_chars() {
        let s = format!("前{}后\u{FFFD}\u{FFFD}完", "\u{FFFD}".repeat(18));
        assert_eq!(fold_replacement_chars(&s, 3), "前[?×18]后\u{FFFD}\u{FFFD}完");
    }

    #[test]
    fn test_sanitize_outbound_text() {
        assert_eq!(sanitize_outbound_text("你好\r\n§a世界", 256), "你好a世界");
        assert_eq!(sanitize_outbound_text("abcdef", 3), "abc");
    }
}
