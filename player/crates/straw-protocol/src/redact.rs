//! Log-safe renderings of values that may carry secrets.

use std::fmt;

/// `scheme://host` of a URL, `<path>` for a local path, `<invalid>` otherwise: never the path,
/// query, credentials or fragment, which may carry signed tokens.
#[must_use]
pub fn redact_url(url: &str) -> String {
    if url.starts_with('/') {
        return "<path>".to_owned();
    }
    match url::Url::parse(url) {
        Ok(parsed) => match parsed.host_str() {
            Some(host) => format!("{}://{host}", parsed.scheme()),
            None => format!("{}:", parsed.scheme()),
        },
        Err(_) => "<invalid>".to_owned(),
    }
}

/// A `Debug` stand-in that prints a fixed text instead of the value.
pub(crate) struct Shown<'a>(pub &'a str);

impl fmt::Debug for Shown<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.0)
    }
}

/// `Debug` for a URL field: its [`redact_url`] form.
pub(crate) struct UrlShown<'a>(pub &'a str);

impl fmt::Debug for UrlShown<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&redact_url(self.0))
    }
}

/// `Debug` for a header list: the count only.
pub(crate) struct HeadersShown(pub usize);

impl fmt::Debug for HeadersShown {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "<{} headers>", self.0)
    }
}

#[cfg(test)]
mod tests {
    use super::redact_url;

    #[test]
    fn keeps_only_scheme_and_host() {
        assert_eq!(redact_url("https://user:pw@media.example.com:8443/a/b?sig=secret#x"), "https://media.example.com");
        assert_eq!(redact_url("/home/someone/video.mkv"), "<path>");
        assert_eq!(redact_url("fake://seconds/3"), "fake://seconds");
        assert_eq!(redact_url("not a url"), "<invalid>");
    }
}
