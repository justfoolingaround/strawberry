use crate::Error;

fn take(data: &mut &[u8]) -> Result<u8, Error> {
    let (&b, rest) = data.split_first().ok_or(Error::Invalid)?;
    *data = rest;
    Ok(b)
}

fn size(data: &mut &[u8]) -> Result<usize, Error> {
    let mut value = 0u64;
    for i in 0..8 {
        let b = take(data)?;
        value |= u64::from(b & 127) << (7 * i);
        if b < 128 {
            return value.try_into().map_err(|_| Error::Invalid);
        }
    }
    Err(Error::Invalid)
}

pub(crate) fn obus(mut data: &[u8]) -> Result<Vec<Vec<u8>>, Error> {
    let mut out = Vec::new();
    while !data.is_empty() {
        let h = take(&mut data)?;
        if h & 128 != 0 {
            return Err(Error::Invalid);
        }
        let mut obu = vec![h & !2];
        if h & 4 != 0 {
            obu.push(take(&mut data)?);
        }
        let len = if h & 2 != 0 { size(&mut data)? } else { data.len() };
        let (body, rest) = data.split_at_checked(len).ok_or(Error::Invalid)?;
        data = rest;
        if !matches!(h >> 3, 2 | 8 | 15) {
            obu.extend_from_slice(body);
            out.push(obu);
        }
    }
    Ok(out)
}

fn width(n: usize) -> usize {
    (n.ilog2() as usize) / 7 + 1
}

fn render(parts: &[&[u8]], flags: u8) -> Vec<u8> {
    let count = parts.len();
    let mut p = vec![flags | if count <= 3 { (count as u8) << 4 } else { 0 }];
    for (i, part) in parts.iter().enumerate() {
        if count > 3 || i + 1 < count {
            let mut n = part.len();
            while n >= 128 {
                p.push(n as u8 | 128);
                n >>= 7;
            }
            p.push(n as u8);
        }
        p.extend_from_slice(part);
    }
    p
}

fn distribute(obus: &[Vec<u8>], budget: usize) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    let mut index = 0;
    let mut offset = 0;
    while index < obus.len() {
        let mut flags = if offset > 0 {
            128
        } else if index == 0 && obus[0][0] >> 3 == 1 {
            8
        } else {
            0
        };
        let mut parts: Vec<&[u8]> = Vec::new();
        let mut room = budget - 1;
        while index < obus.len() {
            // W=1..3 omits the final size until another element follows.
            let extra = if (1..=3).contains(&parts.len()) { width(parts[parts.len() - 1].len()) } else { 0 };
            let explicit = parts.len() >= 3;
            if room <= extra + usize::from(explicit) {
                break;
            }
            room -= extra;
            let tail = &obus[index][offset..];
            let mut n = tail.len().min(room);
            if explicit {
                while n + width(n) > room {
                    n -= 1;
                }
                room -= width(n);
            }
            parts.push(&tail[..n]);
            room -= n;
            if n < tail.len() {
                offset += n;
                flags |= 64;
                break;
            }
            index += 1;
            offset = 0;
        }
        out.push(render(&parts, flags));
    }
    out
}

pub(super) fn pack(data: &[u8], budget: usize) -> Result<Vec<Vec<u8>>, Error> {
    let obus = obus(data)?;
    if obus.is_empty() {
        return Ok(vec![]);
    }
    if budget < 4 {
        return Err(Error::Budget);
    }
    let packets = distribute(&obus, budget);
    let count = packets.len();
    if count > 1 {
        let unused: usize = packets.iter().map(|p| budget - p.len()).sum();
        if unused > 10 * count {
            let reduced = budget - unused / count + 1;
            if reduced >= 4 {
                let even = distribute(&obus, reduced);
                if even.len() == count {
                    return Ok(even);
                }
            }
        }
    }
    Ok(packets)
}
