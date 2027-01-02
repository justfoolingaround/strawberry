//! Password check on every route.

use std::sync::Arc;

use axum::extract::{Request, State};
use axum::http::header::AUTHORIZATION;
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use secrecy::{ExposeSecret, SecretString};
use subtle::ConstantTimeEq;

use crate::error::ApiError;

/// Whether `given` equals `expected`, in time that depends only on `expected`'s length.
pub(crate) fn password_matches(expected: &[u8], given: &[u8]) -> bool {
    let same_length = (expected.len() as u64).ct_eq(&(given.len() as u64));
    let padded: Vec<u8> = (0..expected.len()).map(|i| given.get(i).copied().unwrap_or(0)).collect();
    (same_length & expected.ct_eq(&padded)).into()
}

/// Middleware: 401 unless `Authorization` carries the password. Never logs either value.
pub(crate) async fn require_password(
    State(password): State<Arc<SecretString>>,
    request: Request,
    next: Next,
) -> Response {
    let given = request.headers().get(AUTHORIZATION).map_or(&b""[..], |v| v.as_bytes());
    if !password_matches(password.expose_secret().as_bytes(), given) {
        return ApiError::unauthorized().into_response();
    }
    next.run(request).await
}

#[cfg(test)]
mod tests {
    use super::password_matches;

    #[test]
    fn compares_whole_password() {
        assert!(password_matches(b"s3cret", b"s3cret"));
        assert!(!password_matches(b"s3cret", b"s3cre"));
        assert!(!password_matches(b"s3cret", b"s3cret!"));
        assert!(!password_matches(b"s3cret", b"S3cret"));
        assert!(!password_matches(b"s3cret", b""));
        assert!(!password_matches(b"s3cret\0", b"s3cret"), "padding must not match a short input");
    }
}
