use crate::{Failure as F, Result};
use reqwest::{
    Client, Response,
    header::{self, HeaderMap},
};
use std::{
    error::Error,
    sync::{Arc, Mutex},
    time::{Duration, SystemTime},
};
use url::Url;

#[derive(Clone, Default)]
/// Per-acquisition request settings. Values are deliberately not printable.
pub struct Requests {
    /// Headers shared by all resources.
    pub headers: HeaderMap,
    /// Apply the proxy connect and inactivity limits to progressive HTTP as well as HLS.
    pub proxy_timeouts: bool,
    /// Additional trusted roots.
    pub roots: Vec<reqwest::Certificate>,
}

#[derive(Clone)]
pub(crate) struct Http {
    client: Client,
    headers: HeaderMap,
    cookies: Arc<Mutex<Vec<Cookie>>>,
}

struct Cookie {
    domain: String,
    host_only: bool,
    path: String,
    secure: bool,
    expires: Option<SystemTime>,
    name: String,
    value: String,
}

fn domain_matches(host: &str, domain: &str) -> bool {
    host == domain
        || host.strip_suffix(domain).is_some_and(|s| s.ends_with('.')) && host.parse::<std::net::IpAddr>().is_err()
}

impl Cookie {
    fn parse(url: &Url, line: &str) -> Option<Self> {
        let mut parts = line.split(';').map(str::trim);
        let (name, value) = parts.next()?.split_once('=')?;
        let host = url.host_str()?;
        let mut item = Self {
            domain: host.into(),
            host_only: true,
            path: url.path().rsplit_once('/')?.0.into(),
            secure: false,
            expires: None,
            name: name.into(),
            value: value.into(),
        };
        let mut age = None;
        for attr in parts {
            let (k, v) = attr.split_once('=').unwrap_or((attr, ""));
            match k.to_ascii_lowercase().as_str() {
                "domain" => {
                    let domain = v.trim_start_matches('.').to_ascii_lowercase();
                    if !domain_matches(host, &domain) || !domain.contains('.') && domain != host {
                        return None;
                    }
                    item.domain = domain;
                    item.host_only = false;
                }
                "path" if v.starts_with('/') => item.path = v.into(),
                "secure" => item.secure = true,
                "expires" => item.expires = httpdate::parse_http_date(v).ok(),
                "max-age" => age = v.parse::<i64>().ok(),
                _ => (),
            }
        }
        if item.path.is_empty() {
            item.path.push('/');
        }
        if let Some(seconds) = age {
            item.expires = SystemTime::now().checked_add(Duration::from_secs(seconds.max(0) as u64));
        }
        Some(item)
    }
    fn matches(&self, url: &Url) -> bool {
        let host = url.host_str().unwrap_or_default();
        (host == self.domain || !self.host_only && domain_matches(host, &self.domain))
            && (!self.secure || url.scheme() == "https")
            && self.expires.is_none_or(|t| t > SystemTime::now())
            && url
                .path()
                .strip_prefix(&self.path)
                .is_some_and(|rest| rest.is_empty() || rest.starts_with('/') || self.path.ends_with('/'))
    }
}

pub(crate) fn transport(e: &reqwest::Error) -> F {
    if e.is_timeout() {
        return F::Stall;
    }
    let mut cause = e.source();
    while let Some(err) = cause {
        if err.to_string().to_ascii_lowercase().contains("certificate") {
            return F::Certificate;
        }
        cause = err.source();
    }
    F::Transport
}

impl Requests {
    pub(crate) fn client(&self, proxy: bool) -> Result<Http> {
        let mut builder = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36");
        if proxy || self.proxy_timeouts {
            builder = builder.connect_timeout(Duration::from_secs(15)).read_timeout(Duration::from_secs(30));
        }
        for root in &self.roots {
            builder = builder.add_root_certificate(root.clone());
        }
        Ok(Http {
            client: builder.build().map_err(|e| transport(&e))?,
            headers: self.headers.clone(),
            cookies: Arc::default(),
        })
    }
}

impl Http {
    pub(crate) fn share_cookies(&mut self, other: &Self) {
        self.cookies = other.cookies.clone();
    }
    pub(crate) async fn get(
        &self,
        mut url: Url,
        range: Option<String>,
        validator: Option<&header::HeaderValue>,
    ) -> Result<Response> {
        let mut headers = self.headers.clone();
        if let Some(range) = range {
            headers.insert(header::RANGE, range.parse().map_err(|_| F::Range)?);
        }
        if let Some(tag) = validator {
            headers.insert(header::IF_RANGE, tag.clone());
        }
        for _ in 0..=10 {
            if !matches!(url.scheme(), "http" | "https") || !url.username().is_empty() || url.password().is_some() {
                return Err(F::Transport);
            }
            let mut request = headers.clone();
            let mut values: Vec<_> =
                headers.get_all(header::COOKIE).iter().map(|v| v.to_str().unwrap_or_default().to_owned()).collect();
            for c in self.cookies.lock().unwrap().iter().filter(|c| c.matches(&url)) {
                values.push(format!("{}={}", c.name, c.value));
            }
            if !values.is_empty() {
                request.insert(header::COOKIE, values.join("; ").parse().map_err(|_| F::Transport)?);
            }
            let request = self.client.get(url.clone()).headers(request);
            #[cfg(test)]
            let response = if url.host_str() == Some("fixture.invalid") {
                crate::wire::local(request.build().map_err(|_| F::Transport)?).await?
            } else {
                request.send().await.map_err(|e| transport(&e))?
            };
            #[cfg(not(test))]
            let response = request.send().await.map_err(|e| transport(&e))?;
            for line in response.headers().get_all(header::SET_COOKIE) {
                if let Some(c) = line.to_str().ok().and_then(|s| Cookie::parse(&url, s)) {
                    let mut jar = self.cookies.lock().unwrap();
                    jar.retain(|old| {
                        (old.name.as_str(), &old.domain, &old.path) != (c.name.as_str(), &c.domain, &c.path)
                    });
                    jar.push(c);
                }
            }
            let status = response.status().as_u16();
            if matches!(status, 301 | 302 | 303 | 307 | 308) {
                let next = field(&response, header::LOCATION).and_then(|s| url.join(s).ok()).ok_or(F::Transport)?;
                if url.origin() != next.origin() {
                    for name in [header::AUTHORIZATION, header::COOKIE, header::PROXY_AUTHORIZATION, header::HOST] {
                        headers.remove(name);
                    }
                }
                url = next;
            } else if status == 416 {
                return Err(F::Range);
            } else if !response.status().is_success() {
                return Err(F::Status(status));
            } else {
                return Ok(response);
            }
        }
        Err(F::Transport)
    }
}

fn field(response: &Response, name: header::HeaderName) -> Option<&str> {
    response.headers().get(name)?.to_str().ok()
}

pub(crate) struct Body {
    pub response: Response,
    pub total: Option<u64>,
    pub end: Option<u64>,
    pub ranges: bool,
    pub validator: Option<header::HeaderValue>,
}

impl Body {
    pub(crate) fn validate(response: Response, start: u64, limit: Option<u64>) -> Result<Self> {
        let length = response.content_length();
        let partial = response.status() == 206;
        let (end, total) = if partial {
            let raw = field(&response, header::CONTENT_RANGE).and_then(|s| s.strip_prefix("bytes ")).ok_or(F::Range)?;
            let (span, total) = raw.split_once('/').ok_or(F::Range)?;
            let (a, b) = span.split_once('-').ok_or(F::Range)?;
            let end = b.parse::<u64>().ok().and_then(|v| v.checked_add(1)).ok_or(F::Range)?;
            let total = if total == "*" { None } else { Some(total.parse().map_err(|_| F::Range)?) };
            if a.parse() != Ok(start)
                || end <= start
                || length.is_some_and(|n| n != end - start)
                || total.is_some_and(|n| end > n)
                || limit.is_some_and(|n| end != n)
            {
                return Err(F::Range);
            }
            (Some(end), total)
        } else if start != 0 || limit.is_some() || response.status() != 200 {
            return Err(F::Range);
        } else {
            (length, length)
        };
        let ranges =
            partial || field(&response, header::ACCEPT_RANGES).is_some_and(|s| s.eq_ignore_ascii_case("bytes"));
        let validator = response
            .headers()
            .get(header::ETAG)
            .filter(|t| !t.as_bytes().starts_with(b"W/"))
            .or_else(|| response.headers().get(header::LAST_MODIFIED))
            .cloned();
        Ok(Self { response, total, end, ranges, validator })
    }

    pub(crate) async fn resume(&self, http: &Http, url: Url, start: u64) -> Result<Self> {
        let response = http.get(url, Some(format!("bytes={start}-")), self.validator.as_ref()).await?;
        let mut next = Self::validate(response, start, None)?;
        if self.total.zip(next.total).is_some_and(|(a, b)| a != b)
            || self.total.zip(next.end).is_some_and(|(n, b)| b > n)
            || self.validator.as_ref().zip(next.validator.as_ref()).is_some_and(|(a, b)| a != b)
        {
            return Err(F::Range);
        }
        next.total = next.total.or(self.total);
        next.validator = next.validator.or_else(|| self.validator.clone());
        Ok(next)
    }
}
