//! Yggdrasil（皮肤站/外置登录）认证与 Mojang SHA-1 服务端哈希。

use std::fmt;

use reqwest::Client;
use serde::{Deserialize, Serialize};
use sha1::{Digest, Sha1};
use uuid::Uuid;

#[derive(Clone)]
pub struct AuthSession {
    pub username: String,
    pub uuid: Uuid,
    pub access_token: String,
}

impl fmt::Debug for AuthSession {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        // 严防调试日志泄露 access_token
        f.debug_struct("AuthSession")
            .field("username", &self.username)
            .field("uuid", &self.uuid)
            .field("access_token", &"[REDACTED]")
            .finish()
    }
}

#[derive(Debug)]
pub enum YggdrasilError {
    /// 凭据错误、账号未选角色或 URL 配置非法（重试无意义）
    Permanent(String),
    /// 令牌失效/过期（可尝试重新 authenticate 后再 join）
    TokenExpired(String),
    /// 网络超时、5xx 或临时限流（可退避重试）
    Transient(String),
}

impl YggdrasilError {
    pub fn message(&self) -> &str {
        match self {
            Self::Permanent(s) | Self::TokenExpired(s) | Self::Transient(s) => s,
        }
    }
}

impl fmt::Display for YggdrasilError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.message())
    }
}

#[derive(Serialize)]
struct AuthRequest<'a> {
    agent: AuthAgent<'a>,
    username: &'a str,
    password: &'a str,
    #[serde(rename = "requestUser")]
    request_user: bool,
}

#[derive(Serialize)]
struct AuthAgent<'a> {
    name: &'a str,
    version: u32,
}

#[derive(Deserialize)]
struct AuthResponse {
    #[serde(rename = "accessToken")]
    access_token: String,
    #[serde(rename = "selectedProfile")]
    selected_profile: Option<AuthProfile>,
}

#[derive(Deserialize)]
struct AuthProfile {
    id: String,
    name: String,
}

#[derive(Serialize)]
struct JoinRequest<'a> {
    #[serde(rename = "accessToken")]
    access_token: &'a str,
    #[serde(rename = "selectedProfile")]
    selected_profile: &'a str,
    #[serde(rename = "serverId")]
    server_id: &'a str,
}

fn validate_auth_root(auth_server_url: &str) -> Result<String, YggdrasilError> {
    let root = auth_server_url.trim().trim_end_matches('/');
    if root.is_empty() {
        return Err(YggdrasilError::Permanent(
            "auth=yggdrasil 但未设置 auth_server_url".to_string(),
        ));
    }
    if !root.starts_with("https://") && !root.starts_with("http://") {
        return Err(YggdrasilError::Permanent(
            "auth_server_url 必须以 http:// 或 https:// 开头".to_string(),
        ));
    }
    Ok(root.to_string())
}

fn truncate_error_body(body: &str) -> String {
    let clean: String = body.chars().take(240).collect();
    clean.replace('\n', " ").replace('\r', " ")
}

/// 计算 Minecraft 协议专用的有符号 Big-Endian SHA-1 十六进制哈希。
/// 规则：若最高位为 1（负数），按二进制补码取反加 1 并加 '-' 前缀，去掉前导 0。
pub fn minecraft_server_hash(server_id: &str, shared_secret: &[u8], public_key_der: &[u8]) -> String {
    let mut hasher = Sha1::new();
    hasher.update(server_id.as_bytes());
    hasher.update(shared_secret);
    hasher.update(public_key_der);
    let mut digest: [u8; 20] = hasher.finalize().into();

    let negative = (digest[0] & 0x80) != 0;
    if negative {
        let mut carry = 1u16;
        for b in digest.iter_mut().rev() {
            let v = (!*b) as u16 + carry;
            *b = v as u8;
            carry = v >> 8;
        }
    }

    let mut hex = String::with_capacity(41);
    for b in digest {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    let trimmed = hex.trim_start_matches('0');
    let body = if trimmed.is_empty() { "0" } else { trimmed };
    if negative {
        format!("-{body}")
    } else {
        body.to_string()
    }
}

/// 调用 Yggdrasil `{auth_server_url}/authserver/authenticate` 获取会话令牌。
/// 注意：绝不在错误或日志中打印明文密码或 accessToken。
pub async fn yggdrasil_authenticate(
    client: &Client,
    auth_server_url: &str,
    username: &str,
    password: &str,
) -> Result<AuthSession, YggdrasilError> {
    let root = validate_auth_root(auth_server_url)?;
    if username.trim().is_empty() || password.is_empty() {
        return Err(YggdrasilError::Permanent(
            "yggdrasil 登录需要非空 username 与 password".to_string(),
        ));
    }
    let url = format!("{root}/authserver/authenticate");
    let body = AuthRequest {
        agent: AuthAgent { name: "Minecraft", version: 1 },
        username,
        password,
        request_user: false,
    };

    let resp = client
        .post(&url)
        .json(&body)
        .send()
        .await
        .map_err(|e| YggdrasilError::Transient(format!("yggdrasil authenticate 请求失败: {e}")))?;
    let status = resp.status();
    if !status.is_success() {
        let text = truncate_error_body(&resp.text().await.unwrap_or_default());
        let msg = format!("yggdrasil authenticate HTTP {status}: {text}");
        return if status.as_u16() == 401 || status.as_u16() == 403 {
            Err(YggdrasilError::Permanent(msg))
        } else {
            Err(YggdrasilError::Transient(msg))
        };
    }

    let parsed: AuthResponse = resp
        .json()
        .await
        .map_err(|e| YggdrasilError::Transient(format!("yggdrasil authenticate 解析失败: {e}")))?;
    let profile = parsed.selected_profile.ok_or_else(|| {
        YggdrasilError::Permanent("yggdrasil 账号未绑定游戏角色 (selectedProfile 为空)".to_string())
    })?;
    let uuid = Uuid::parse_str(&profile.id)
        .map_err(|e| YggdrasilError::Permanent(format!("yggdrasil profile id 解析失败: {e}")))?;

    Ok(AuthSession {
        username: profile.name,
        uuid,
        access_token: parsed.access_token,
    })
}

/// 调用 Yggdrasil `{auth_server_url}/sessionserver/session/minecraft/join` 完成正版/外置进服握手。
pub async fn yggdrasil_join_server(
    client: &Client,
    auth_server_url: &str,
    session: &AuthSession,
    server_hash: &str,
) -> Result<(), YggdrasilError> {
    let root = validate_auth_root(auth_server_url)?;
    let url = format!("{root}/sessionserver/session/minecraft/join");
    let profile_hex = session.uuid.simple().to_string();
    let body = JoinRequest {
        access_token: &session.access_token,
        selected_profile: &profile_hex,
        server_id: server_hash,
    };

    let resp = client
        .post(&url)
        .json(&body)
        .send()
        .await
        .map_err(|e| YggdrasilError::Transient(format!("yggdrasil join 请求失败: {e}")))?;
    let status = resp.status();
    if !status.is_success() {
        let text = truncate_error_body(&resp.text().await.unwrap_or_default());
        let msg = format!("yggdrasil join HTTP {status}: {text}");
        return if status.as_u16() == 401 || status.as_u16() == 403 {
            Err(YggdrasilError::TokenExpired(msg))
        } else {
            Err(YggdrasilError::Transient(msg))
        };
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_minecraft_server_hash_known_vectors() {
        assert_eq!(minecraft_server_hash("Notch", &[], &[]), "4ed1f46bbe04bc756bcb17c0c7ce3e4632f06a48");
        assert_eq!(minecraft_server_hash("jeb_", &[], &[]), "-7c9d5b0044c130109a5d7b5fb5c317c02b4e28c1");
        assert_eq!(minecraft_server_hash("simon", &[], &[]), "88e16a1019277b15d58faf0541e11910eb756f6");
    }

    #[test]
    fn test_auth_session_debug_redacts_token() {
        let s = AuthSession {
            username: "tester".into(),
            uuid: Uuid::nil(),
            access_token: "super-secret-token".into(),
        };
        let dbg = format!("{s:?}");
        assert!(!dbg.contains("super-secret-token"));
        assert!(dbg.contains("[REDACTED]"));
    }

    #[test]
    fn test_validate_auth_root() {
        assert!(validate_auth_root("").is_err());
        assert!(validate_auth_root("ftp://example.com").is_err());
        assert_eq!(
            validate_auth_root("https://skin.example.com/api/yggdrasil/").unwrap(),
            "https://skin.example.com/api/yggdrasil"
        );
    }
}
