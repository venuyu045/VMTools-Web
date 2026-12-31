//! 极简匿名 NBT 聊天组件解析器（用于解析 MC 1.20.4+/26.3 system_chat、kick_disconnect、death_combat_event）。
//!
//! 特点：
//! - 零外部 NBT crate 依赖，带最大递归深度与越界/溢出保护（防恶意嵌套包栈溢出或超大数组攻击）；
//! - 自动走 CESU-8 兼容解码（无损还原 6 字节代理对 emoji）；
//! - 支持 text / extra / translate（含 %s、%1$s..%9$s、%%）/ fallback / color 拼成带 § 码的字符串。

use std::io;

use crate::varint::decode_utf8_or_cesu8;

const MAX_NBT_DEPTH: usize = 24;
const MAX_NBT_LIST_KEEP: usize = 256;
const MAX_NBT_COMPOUND_FIELDS: usize = 1024;

#[derive(Debug, Clone)]
enum NbtVal {
    String(String),
    List(Vec<NbtVal>),
    Compound(Vec<(String, NbtVal)>),
    Other,
}

#[inline]
fn remaining(buf: &[u8], cursor: usize) -> usize {
    buf.len().saturating_sub(cursor)
}

fn read_nbt_u16(buf: &[u8], cursor: &mut usize) -> io::Result<usize> {
    if remaining(buf, *cursor) < 2 {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT u16 EOF"));
    }
    let v = u16::from_be_bytes([buf[*cursor], buf[*cursor + 1]]) as usize;
    *cursor += 2;
    Ok(v)
}

fn read_nbt_i32(buf: &[u8], cursor: &mut usize) -> io::Result<i32> {
    if remaining(buf, *cursor) < 4 {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT i32 EOF"));
    }
    let v = i32::from_be_bytes([buf[*cursor], buf[*cursor + 1], buf[*cursor + 2], buf[*cursor + 3]]);
    *cursor += 4;
    Ok(v)
}

fn read_nbt_string(buf: &[u8], cursor: &mut usize) -> io::Result<String> {
    let len = read_nbt_u16(buf, cursor)?;
    if remaining(buf, *cursor) < len {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT string EOF"));
    }
    let s = decode_utf8_or_cesu8(&buf[*cursor..*cursor + len]);
    *cursor += len;
    Ok(s)
}

fn skip(buf: &[u8], cursor: &mut usize, n: usize) -> io::Result<()> {
    if remaining(buf, *cursor) < n {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT skip EOF"));
    }
    *cursor += n;
    Ok(())
}

fn read_payload(tag: u8, buf: &[u8], cursor: &mut usize, depth: usize) -> io::Result<NbtVal> {
    if depth > MAX_NBT_DEPTH {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT nesting too deep"));
    }
    match tag {
        0 => Ok(NbtVal::Other), // TAG_End
        1 => { skip(buf, cursor, 1)?; Ok(NbtVal::Other) } // Byte
        2 => { skip(buf, cursor, 2)?; Ok(NbtVal::Other) } // Short
        3 => { skip(buf, cursor, 4)?; Ok(NbtVal::Other) } // Int
        4 => { skip(buf, cursor, 8)?; Ok(NbtVal::Other) } // Long
        5 => { skip(buf, cursor, 4)?; Ok(NbtVal::Other) } // Float
        6 => { skip(buf, cursor, 8)?; Ok(NbtVal::Other) } // Double
        7 => { // ByteArray
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT byte array"));
            }
            skip(buf, cursor, n as usize)?;
            Ok(NbtVal::Other)
        }
        8 => Ok(NbtVal::String(read_nbt_string(buf, cursor)?)), // String
        9 => { // List
            if remaining(buf, *cursor) < 5 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT list header EOF"));
            }
            let elem_tag = buf[*cursor];
            *cursor += 1;
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT list"));
            }
            let count = n as usize;
            if elem_tag == 0 {
                if count > 0 {
                    return Err(io::Error::new(io::ErrorKind::InvalidData, "non-empty TAG_End list"));
                }
                return Ok(NbtVal::List(Vec::new()));
            }
            // 每个非 TAG_End 元素至少占 1 字节，提前拦截伪造超大 count 的恶意包
            if count > remaining(buf, *cursor) {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT list exceeds buffer"));
            }
            let cap = count.min(MAX_NBT_LIST_KEEP);
            let mut items = Vec::with_capacity(cap);
            for _ in 0..count {
                let v = read_payload(elem_tag, buf, cursor, depth + 1)?;
                if items.len() < MAX_NBT_LIST_KEEP {
                    items.push(v);
                }
            }
            Ok(NbtVal::List(items))
        }
        10 => { // Compound
            let mut fields = Vec::new();
            let mut field_count: usize = 0;
            loop {
                if *cursor >= buf.len() {
                    return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT compound EOF"));
                }
                let t = buf[*cursor];
                *cursor += 1;
                if t == 0 {
                    break;
                }
                field_count += 1;
                if field_count > MAX_NBT_COMPOUND_FIELDS {
                    return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT compound too many fields"));
                }
                let name = read_nbt_string(buf, cursor)?;
                let val = read_payload(t, buf, cursor, depth + 1)?;
                // 仅保留渲染文本所需的键，避免无用属性占用内存。
                // 注意：MC 1.20.3+/26.3 的异构 NBT 列表会把纯字符串元素包装为单键 Compound `{ "": "..." }`，
                // 必须保留空字符串键 `""`，否则如 `[粉丝群]` 等含异构 extra 的聊天内容会被整段丢弃。
                if matches!(name.as_str(), "" | "text" | "extra" | "translate" | "with" | "color" | "fallback" | "selector" | "keybind") {
                    fields.push((name, val));
                }
            }
            Ok(NbtVal::Compound(fields))
        }
        11 => { // IntArray
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT int array"));
            }
            let bytes = (n as usize)
                .checked_mul(4)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "NBT int array overflow"))?;
            skip(buf, cursor, bytes)?;
            Ok(NbtVal::Other)
        }
        12 => { // LongArray
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT long array"));
            }
            let bytes = (n as usize)
                .checked_mul(8)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "NBT long array overflow"))?;
            skip(buf, cursor, bytes)?;
            Ok(NbtVal::Other)
        }
        other => Err(io::Error::new(io::ErrorKind::InvalidData, format!("Unknown NBT tag {other}"))),
    }
}

fn color_to_section(color: &str) -> Option<&'static str> {
    match color {
        "black" => Some("§0"),
        "dark_blue" => Some("§1"),
        "dark_green" => Some("§2"),
        "dark_aqua" => Some("§3"),
        "dark_red" => Some("§4"),
        "dark_purple" => Some("§5"),
        "gold" => Some("§6"),
        "gray" => Some("§7"),
        "dark_gray" => Some("§8"),
        "blue" => Some("§9"),
        "green" => Some("§a"),
        "aqua" => Some("§b"),
        "red" => Some("§c"),
        "light_purple" => Some("§d"),
        "yellow" => Some("§e"),
        "white" => Some("§f"),
        _ => None,
    }
}

fn format_translate(template: &str, args: &[String], out: &mut String) {
    let mut arg_idx = 0usize;
    let mut chars = template.chars().peekable();
    let mut matched_any = false;
    while let Some(c) = chars.next() {
        if c == '%' {
            match chars.peek().copied() {
                Some('%') => {
                    let _ = chars.next();
                    out.push('%');
                    matched_any = true;
                }
                Some('s') => {
                    let _ = chars.next();
                    if let Some(rep) = args.get(arg_idx) {
                        out.push_str(rep);
                    }
                    arg_idx += 1;
                    matched_any = true;
                }
                Some(d) if d.is_ascii_digit() => {
                    let mut clone = chars.clone();
                    let mut num = 0usize;
                    let mut digits = 0usize;
                    while let Some(ch) = clone.peek().copied() {
                        if ch.is_ascii_digit() && digits < 3 {
                            num = num * 10 + (ch as u8 - b'0') as usize;
                            digits += 1;
                            let _ = clone.next();
                        } else {
                            break;
                        }
                    }
                    if digits > 0 && clone.next() == Some('$') && clone.next() == Some('s') {
                        chars = clone;
                        if num >= 1 {
                            if let Some(rep) = args.get(num - 1) {
                                out.push_str(rep);
                            }
                        }
                        matched_any = true;
                    } else {
                        out.push(c);
                    }
                }
                _ => out.push(c),
            }
        } else {
            out.push(c);
        }
    }
    if !matched_any && !args.is_empty() {
        out.push(' ');
        out.push_str(&args.join(" "));
    }
}

fn render_val(val: &NbtVal, out: &mut String) {
    match val {
        NbtVal::String(s) => out.push_str(s),
        NbtVal::List(items) => {
            for item in items {
                render_val(item, out);
            }
        }
        NbtVal::Compound(fields) => {
            let color = fields.iter().find(|(k, _)| k == "color").and_then(|(_, v)| {
                if let NbtVal::String(s) = v { color_to_section(s) } else { None }
            });
            if let Some(code) = color {
                out.push_str(code);
            }
            if let Some((_, v)) = fields.iter().find(|(k, _)| k == "text") {
                render_val(v, out);
            } else if let Some((_, v)) = fields.iter().find(|(k, _)| k.is_empty()) {
                // MC 1.20.3+/26.3 异构列表包装元素 `{ "": "文本" }` 或 `{ "": { ... } }`
                render_val(v, out);
            } else if let Some((_, NbtVal::String(key))) = fields.iter().find(|(k, _)| k == "translate") {
                let fallback = fields.iter().find(|(k, _)| k == "fallback").and_then(|(_, v)| {
                    if let NbtVal::String(s) = v { Some(s.as_str()) } else { None }
                });
                let template = fallback.unwrap_or(key.as_str());
                if let Some((_, NbtVal::List(args))) = fields.iter().find(|(k, _)| k == "with") {
                    let rendered_args: Vec<String> = args
                        .iter()
                        .map(|a| {
                            let mut s = String::new();
                            render_val(a, &mut s);
                            s
                        })
                        .collect();
                    format_translate(template, &rendered_args, out);
                } else {
                    out.push_str(template);
                }
            } else if let Some((_, v)) = fields.iter().find(|(k, _)| k == "selector" || k == "keybind") {
                render_val(v, out);
            }
            if let Some((_, extra)) = fields.iter().find(|(k, _)| k == "extra") {
                render_val(extra, out);
            }
            if color.is_some() {
                out.push_str("§r");
            }
        }
        NbtVal::Other => {}
    }
}

/// 通用只读 NBT 节点（供 Servux 方块实体/元数据解码使用，带深度与元素数上限保护）。
#[derive(Debug, Clone)]
pub enum NbtTag {
    End,
    Byte(i8),
    Short(i16),
    Int(i32),
    Long(i64),
    Float(f32),
    Double(f64),
    ByteArray(Vec<u8>),
    String(String),
    List(Vec<NbtTag>),
    Compound(Vec<(String, NbtTag)>),
    IntArray(Vec<i32>),
    LongArray(Vec<i64>),
}

impl NbtTag {
    pub fn as_compound(&self) -> Option<&[(String, NbtTag)]> {
        match self {
            NbtTag::Compound(fields) => Some(fields.as_slice()),
            _ => None,
        }
    }

    pub fn get(&self, key: &str) -> Option<&NbtTag> {
        self.as_compound()
            .and_then(|fields| fields.iter().find(|(k, _)| k == key).map(|(_, v)| v))
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            NbtTag::String(s) => Some(s.as_str()),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            NbtTag::Byte(v) => Some(*v as i64),
            NbtTag::Short(v) => Some(*v as i64),
            NbtTag::Int(v) => Some(*v as i64),
            NbtTag::Long(v) => Some(*v),
            NbtTag::Float(v) => Some(*v as i64),
            NbtTag::Double(v) => Some(*v as i64),
            _ => None,
        }
    }

    pub fn as_list(&self) -> Option<&[NbtTag]> {
        match self {
            NbtTag::List(items) => Some(items.as_slice()),
            _ => None,
        }
    }

    /// 安全转换为 serde_json::Value（供 Servux 实体/方块实体 NBT 输出，限深防栈溢出）。
    pub fn to_json(&self) -> serde_json::Value {
        self.to_json_depth(0)
    }

    fn to_json_depth(&self, depth: usize) -> serde_json::Value {
        use serde_json::{Map, Value};
        if depth > 16 {
            return Value::Null;
        }
        match self {
            NbtTag::End => Value::Null,
            NbtTag::Byte(v) => Value::from(*v),
            NbtTag::Short(v) => Value::from(*v),
            NbtTag::Int(v) => Value::from(*v),
            NbtTag::Long(v) => Value::from(*v),
            NbtTag::Float(v) => Value::from(*v),
            NbtTag::Double(v) => Value::from(*v),
            NbtTag::ByteArray(a) => Value::Array(a.iter().take(256).map(|b| Value::from(*b)).collect()),
            NbtTag::String(s) => Value::String(s.clone()),
            NbtTag::List(items) => Value::Array(items.iter().take(256).map(|x| x.to_json_depth(depth + 1)).collect()),
            NbtTag::Compound(fields) => {
                let mut m = Map::new();
                for (k, v) in fields.iter().take(256) {
                    m.insert(k.clone(), v.to_json_depth(depth + 1));
                }
                Value::Object(m)
            }
            NbtTag::IntArray(a) => Value::Array(a.iter().take(256).map(|x| Value::from(*x)).collect()),
            NbtTag::LongArray(a) => Value::Array(a.iter().take(256).map(|x| Value::from(*x)).collect()),
        }
    }
}

const MAX_FULL_NBT_DEPTH: usize = 32;
const MAX_FULL_NBT_LIST: usize = 4096;
const MAX_FULL_NBT_COMPOUND_FIELDS: usize = 1024;
const MAX_FULL_NBT_ARRAY_BYTES: usize = 4 * 1024 * 1024;

fn read_nbt_i64(buf: &[u8], cursor: &mut usize) -> io::Result<i64> {
    if remaining(buf, *cursor) < 8 {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT i64 EOF"));
    }
    let mut bytes = [0u8; 8];
    bytes.copy_from_slice(&buf[*cursor..*cursor + 8]);
    *cursor += 8;
    Ok(i64::from_be_bytes(bytes))
}

fn read_full_tag_payload(tag: u8, buf: &[u8], cursor: &mut usize, depth: usize) -> io::Result<NbtTag> {
    if depth > MAX_FULL_NBT_DEPTH {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT nesting too deep"));
    }
    match tag {
        0 => Ok(NbtTag::End),
        1 => {
            if remaining(buf, *cursor) < 1 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT byte EOF"));
            }
            let v = buf[*cursor] as i8;
            *cursor += 1;
            Ok(NbtTag::Byte(v))
        }
        2 => {
            if remaining(buf, *cursor) < 2 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT short EOF"));
            }
            let v = i16::from_be_bytes([buf[*cursor], buf[*cursor + 1]]);
            *cursor += 2;
            Ok(NbtTag::Short(v))
        }
        3 => Ok(NbtTag::Int(read_nbt_i32(buf, cursor)?)),
        4 => Ok(NbtTag::Long(read_nbt_i64(buf, cursor)?)),
        5 => {
            if remaining(buf, *cursor) < 4 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT float EOF"));
            }
            let v = f32::from_be_bytes([buf[*cursor], buf[*cursor + 1], buf[*cursor + 2], buf[*cursor + 3]]);
            *cursor += 4;
            Ok(NbtTag::Float(v))
        }
        6 => {
            if remaining(buf, *cursor) < 8 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT double EOF"));
            }
            let mut bytes = [0u8; 8];
            bytes.copy_from_slice(&buf[*cursor..*cursor + 8]);
            *cursor += 8;
            Ok(NbtTag::Double(f64::from_be_bytes(bytes)))
        }
        7 => {
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT byte array"));
            }
            let len = n as usize;
            if len > MAX_FULL_NBT_ARRAY_BYTES || len > remaining(buf, *cursor) {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT byte array too large or EOF"));
            }
            let data = buf[*cursor..*cursor + len].to_vec();
            *cursor += len;
            Ok(NbtTag::ByteArray(data))
        }
        8 => Ok(NbtTag::String(read_nbt_string(buf, cursor)?)),
        9 => {
            if remaining(buf, *cursor) < 5 {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT list header EOF"));
            }
            let elem_tag = buf[*cursor];
            *cursor += 1;
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT list"));
            }
            let count = n as usize;
            if elem_tag == 0 {
                if count > 0 {
                    return Err(io::Error::new(io::ErrorKind::InvalidData, "non-empty TAG_End list"));
                }
                return Ok(NbtTag::List(Vec::new()));
            }
            if count > remaining(buf, *cursor) {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT list exceeds buffer"));
            }
            let cap = count.min(MAX_FULL_NBT_LIST);
            let mut items = Vec::with_capacity(cap);
            for _ in 0..count {
                let v = read_full_tag_payload(elem_tag, buf, cursor, depth + 1)?;
                if items.len() < MAX_FULL_NBT_LIST {
                    items.push(v);
                }
            }
            Ok(NbtTag::List(items))
        }
        10 => {
            let mut fields = Vec::new();
            let mut field_count: usize = 0;
            loop {
                if *cursor >= buf.len() {
                    return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT compound EOF"));
                }
                let t = buf[*cursor];
                *cursor += 1;
                if t == 0 {
                    break;
                }
                field_count += 1;
                if field_count > MAX_FULL_NBT_COMPOUND_FIELDS {
                    return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT compound too many fields"));
                }
                let name = read_nbt_string(buf, cursor)?;
                let val = read_full_tag_payload(t, buf, cursor, depth + 1)?;
                fields.push((name, val));
            }
            Ok(NbtTag::Compound(fields))
        }
        11 => {
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT int array"));
            }
            let count = n as usize;
            let bytes = count
                .checked_mul(4)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "NBT int array overflow"))?;
            if bytes > MAX_FULL_NBT_ARRAY_BYTES || bytes > remaining(buf, *cursor) {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT int array too large or EOF"));
            }
            let mut arr = Vec::with_capacity(count.min(MAX_FULL_NBT_LIST));
            for _ in 0..count {
                let v = read_nbt_i32(buf, cursor)?;
                if arr.len() < MAX_FULL_NBT_LIST {
                    arr.push(v);
                }
            }
            Ok(NbtTag::IntArray(arr))
        }
        12 => {
            let n = read_nbt_i32(buf, cursor)?;
            if n < 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "negative NBT long array"));
            }
            let count = n as usize;
            let bytes = count
                .checked_mul(8)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "NBT long array overflow"))?;
            if bytes > MAX_FULL_NBT_ARRAY_BYTES || bytes > remaining(buf, *cursor) {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "NBT long array too large or EOF"));
            }
            let mut arr = Vec::with_capacity(count.min(MAX_FULL_NBT_LIST));
            for _ in 0..count {
                let v = read_nbt_i64(buf, cursor)?;
                if arr.len() < MAX_FULL_NBT_LIST {
                    arr.push(v);
                }
            }
            Ok(NbtTag::LongArray(arr))
        }
        other => Err(io::Error::new(io::ErrorKind::InvalidData, format!("Unknown NBT tag {other}"))),
    }
}

/// 解析完整的根 NBT Compound，自动兼容 MC 1.20.2+ 匿名根与带根名的标准 NBT。
pub fn parse_nbt_compound_auto(buf: &[u8]) -> io::Result<NbtTag> {
    if buf.is_empty() {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "empty NBT buffer"));
    }
    let root_tag = buf[0];
    if root_tag == 0 {
        return Ok(NbtTag::Compound(Vec::new()));
    }
    if root_tag != 10 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("expected TAG_Compound(10), got {root_tag}"),
        ));
    }
    // 1) 先按匿名根 NBT（MC 1.20.2+/26.3 网络标准，root tag 后无根名）解析；
    //    仅当完整消费全部字节（避免把空命名根 [0x0a,0x00,0x00,0x00] 误当成 [0x0a,0x00]）时立即返回。
    let mut c_anon = 1usize;
    let first_res = read_full_tag_payload(10, buf, &mut c_anon, 0);
    if first_res.is_ok() && c_anon == buf.len() {
        return first_res;
    }
    // 2) 回退按标准带根名 NBT（root tag + u16 name_len + name）解析
    if buf.len() >= 3 {
        let mut c_named = 1usize;
        if read_nbt_string(buf, &mut c_named).is_ok() {
            if let Ok(tag) = read_full_tag_payload(10, buf, &mut c_named, 0) {
                if c_named == buf.len() || first_res.is_err() {
                    return Ok(tag);
                }
            }
        }
    }
    first_res
}

/// 从字节流读取匿名 NBT（MC 1.20.2+ 网络协议不带根名称）并转换为可读文本。
pub fn parse_anonymous_nbt_text(buf: &[u8], cursor: &mut usize) -> io::Result<String> {
    if *cursor >= buf.len() {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "NBT root tag EOF"));
    }
    let root_tag = buf[*cursor];
    *cursor += 1;
    if root_tag == 0 {
        return Ok(String::new());
    }
    let val = read_payload(root_tag, buf, cursor, 0)?;
    let mut text = String::new();
    render_val(&val, &mut text);
    Ok(text)
}

/// 跳过一个匿名 NBT 根标签（MC 1.20.2+ 网络协议不带根名称），只推进游标不保留数据。
///
/// 供 `PLAYER_INFO` 等包在 `update_display_name` 位被置位时安全跳过展示名 NBT，
/// 避免因未知结构导致同包后续玩家条目读取错位。
pub fn skip_anonymous_nbt(buf: &[u8], cursor: &mut usize) -> io::Result<()> {
    parse_anonymous_nbt_text(buf, cursor).map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_anonymous_nbt_cesu8_text() {
        let mut raw = vec![0x0a, 0x08, 0x00, 0x04, b't', b'e', b'x', b't'];
        let mut s = Vec::new();
        s.extend_from_slice("Hi ".as_bytes());
        s.extend_from_slice(&[0xed, 0xa0, 0xbd, 0xed, 0xb3, 0xa3]);
        raw.extend_from_slice(&(s.len() as u16).to_be_bytes());
        raw.extend_from_slice(&s);
        raw.push(0x00);
        let mut c = 0;
        let out = parse_anonymous_nbt_text(&raw, &mut c).unwrap();
        assert_eq!(out, "Hi 📣");
        assert_eq!(c, raw.len());
    }

    #[test]
    fn test_parse_anonymous_nbt_root_string() {
        let msg = "纯文本根";
        let mut raw = vec![0x08];
        raw.extend_from_slice(&(msg.len() as u16).to_be_bytes());
        raw.extend_from_slice(msg.as_bytes());
        let mut c = 0;
        assert_eq!(parse_anonymous_nbt_text(&raw, &mut c).unwrap(), msg);
    }

    #[test]
    fn test_format_translate_positional_and_percent() {
        let mut out = String::new();
        format_translate(
            "%2$s 击杀了 %1$s (100%%)",
            &["Steve".to_string(), "Zombie".to_string()],
            &mut out,
        );
        assert_eq!(out, "Zombie 击杀了 Steve (100%)");
    }

    #[test]
    fn test_nbt_rejects_non_empty_tag_end_list_and_huge_count() {
        let bad_end = [0x09, 0x00, 0x00, 0x00, 0x00, 0x01];
        let mut c = 0;
        assert!(parse_anonymous_nbt_text(&bad_end, &mut c).is_err());

        let bad_huge = [0x09, 0x01, 0x7f, 0xff, 0xff, 0xff];
        let mut c = 0;
        assert!(parse_anonymous_nbt_text(&bad_huge, &mut c).is_err());
    }

    #[test]
    fn test_parse_heterogeneous_extra_empty_key_wrapper() {
        // 模拟 MC 26.3 异构 extra 列表：
        // { text: "[粉丝群]", extra: [ { "": " 野人King" }, { text: "EXO", color: "dark_aqua" }, { "": ": 你好" } ] }
        fn push_str(buf: &mut Vec<u8>, s: &str) {
            buf.extend_from_slice(&(s.len() as u16).to_be_bytes());
            buf.extend_from_slice(s.as_bytes());
        }
        let mut raw = vec![0x0a];
        // text: "[粉丝群]"
        raw.push(0x08); push_str(&mut raw, "text"); push_str(&mut raw, "[粉丝群]");
        // extra: list of 3 compounds
        raw.push(0x09); push_str(&mut raw, "extra"); raw.push(0x0a); raw.extend_from_slice(&3i32.to_be_bytes());
        // elem 0: { "": " 野人King" }
        raw.push(0x08); push_str(&mut raw, ""); push_str(&mut raw, " 野人King"); raw.push(0x00);
        // elem 1: { text: "EXO", color: "dark_aqua" }
        raw.push(0x08); push_str(&mut raw, "text"); push_str(&mut raw, "EXO");
        raw.push(0x08); push_str(&mut raw, "color"); push_str(&mut raw, "dark_aqua");
        raw.push(0x00);
        // elem 2: { "": ": 你好" }
        raw.push(0x08); push_str(&mut raw, ""); push_str(&mut raw, ": 你好"); raw.push(0x00);
        // end root
        raw.push(0x00);

        let mut c = 0;
        let out = parse_anonymous_nbt_text(&raw, &mut c).unwrap();
        assert_eq!(out, "[粉丝群] 野人King§3EXO§r: 你好");
        assert_eq!(c, raw.len());
    }
}
