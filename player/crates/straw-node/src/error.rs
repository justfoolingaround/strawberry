//! API errors: one JSON body shape for every failure, and extractors that produce it.

use std::time::{SystemTime, UNIX_EPOCH};

use axum::Json;
use axum::extract::{FromRequest, Request};
use axum::http::StatusCode;
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use serde::de::DeserializeOwned;
use straw_protocol::{ErrorBody, ErrorCode};

/// A failed request: what went wrong for programs and for people, rendered as [`ErrorBody`].
///
/// Messages reach the client but are not logged for 4xx statuses (they may quote request
/// values); keep URLs, headers and tokens out of them anyway.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{code:?}: {message}")]
pub struct ApiError {
    /// What went wrong, for programs.
    pub code: ErrorCode,
    /// What went wrong, for people.
    pub message: String,
}

macro_rules! errors {
    ($($(#[$doc:meta])* $name:ident => $code:ident;)*) => {
        $(
            $(#[$doc])*
            pub fn $name(message: impl Into<String>) -> Self {
                Self { code: ErrorCode::$code, message: message.into() }
            }
        )*
    };
}

impl ApiError {
    errors! {
        /// The request makes no sense, or not now.
        bad_request => BadRequest;
        /// This client may not do that.
        forbidden => Forbidden;
        /// No such session or resource.
        not_found => NotFound;
        /// It exists already, or something else has to come first.
        conflict => Conflict;
        /// The client has as much as it may have.
        limit_reached => LimitReached;
        /// The machine has no room for it.
        no_capacity => NoCapacity;
        /// The node is stopping.
        draining => Draining;
        /// The source could not be read.
        unprocessable => Unprocessable;
        /// The engine failed.
        internal => Internal;
    }

    /// No client's token.
    #[must_use]
    pub fn unauthorized() -> Self {
        Self { code: ErrorCode::Unauthorized, message: "no client of this node has that token".into() }
    }

    /// The HTTP status.
    #[must_use]
    pub fn status(&self) -> StatusCode {
        match self.code {
            ErrorCode::BadRequest => StatusCode::BAD_REQUEST,
            ErrorCode::Unauthorized => StatusCode::UNAUTHORIZED,
            ErrorCode::Forbidden => StatusCode::FORBIDDEN,
            ErrorCode::NotFound => StatusCode::NOT_FOUND,
            ErrorCode::Conflict => StatusCode::CONFLICT,
            ErrorCode::LimitReached => StatusCode::TOO_MANY_REQUESTS,
            ErrorCode::NoCapacity | ErrorCode::Draining => StatusCode::SERVICE_UNAVAILABLE,
            ErrorCode::Unprocessable => StatusCode::UNPROCESSABLE_ENTITY,
            ErrorCode::Internal => StatusCode::INTERNAL_SERVER_ERROR,
        }
    }

    fn body(&self, path: &str) -> ErrorBody {
        ErrorBody {
            timestamp: now_ms(),
            status: self.status().as_u16(),
            code: self.code,
            message: self.message.clone(),
            path: path.to_owned(),
        }
    }
}

/// Unix epoch milliseconds now.
#[must_use]
pub fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64)
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        // The path is filled in by `finish_errors`, which sees the request.
        let mut response = (self.status(), Json(self.body(""))).into_response();
        response.extensions_mut().insert(self);
        response
    }
}

/// Outermost middleware: fills the request path into error bodies and logs each request's
/// method, path and status (never headers or query strings).
pub(crate) async fn finish_errors(request: Request, next: Next) -> Response {
    let method = request.method().clone();
    let path = request.uri().path().to_owned();
    let logged = loggable(&path);
    let mut response = next.run(request).await;
    let status = response.status();
    if let Some(error) = response.extensions_mut().remove::<ApiError>() {
        if error.code == ErrorCode::Internal {
            tracing::warn!(%method, path = %logged, %status, message = %error.message, "request failed");
        } else {
            tracing::debug!(%method, path = %logged, code = ?error.code, "request rejected");
        }
        return (status, Json(error.body(&path))).into_response();
    }
    tracing::debug!(%method, path = %logged, %status, "request");
    response
}

/// `Json<T>` whose rejection is a 400 [`ApiError`].
pub(crate) struct JsonBody<T>(pub T);

impl<S: Send + Sync, T: DeserializeOwned> FromRequest<S> for JsonBody<T> {
    type Rejection = ApiError;

    async fn from_request(request: Request, state: &S) -> Result<Self, ApiError> {
        match Json::<T>::from_request(request, state).await {
            Ok(Json(value)) => Ok(Self(value)),
            Err(rejection) => Err(ApiError::bad_request(rejection.body_text())),
        }
    }
}

/// A session's id as logs show it: enough to tell sessions apart, whatever the client put in.
pub(crate) fn tag(id: &str) -> String {
    use std::hash::{Hash, Hasher};
    let mut hasher = std::hash::DefaultHasher::new();
    id.hash(&mut hasher);
    format!("{:08x}", hasher.finish() & 0xffff_ffff)
}

/// A request path as logs show it, with session ids as their tags.
fn loggable(path: &str) -> String {
    match path.strip_prefix("/v2/sessions/") {
        Some(rest) => {
            let (id, tail) = rest.split_once('/').map_or((rest, ""), |(id, tail)| (id, tail));
            let tail = if tail.is_empty() { String::new() } else { format!("/{tail}") };
            format!("/v2/sessions/{}{tail}", tag(id))
        }
        None => path.to_owned(),
    }
}
