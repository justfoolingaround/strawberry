//! API errors: one JSON body shape for every failure, and extractors that produce it.

use std::time::{SystemTime, UNIX_EPOCH};

use axum::Json;
use axum::extract::{FromRequest, FromRequestParts, Query, Request};
use axum::http::StatusCode;
use axum::http::request::Parts;
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use serde::de::DeserializeOwned;
use straw_protocol::ErrorBody;

/// A failed request: an HTTP status and a message, rendered as [`ErrorBody`].
///
/// Messages reach the client but are not logged for 4xx statuses (they may quote request
/// values); keep URLs, headers and tokens out of them anyway.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{status}: {message}")]
pub struct ApiError {
    /// The HTTP status.
    pub status: StatusCode,
    /// What went wrong, for people.
    pub message: String,
}

impl ApiError {
    /// 422: the source could not be processed.
    pub fn unprocessable(message: impl Into<String>) -> Self {
        Self::new(StatusCode::UNPROCESSABLE_ENTITY, message)
    }
    /// An error with any status.
    pub fn new(status: StatusCode, message: impl Into<String>) -> Self {
        Self { status, message: message.into() }
    }

    /// 400: the request is invalid.
    pub fn bad_request(message: impl Into<String>) -> Self {
        Self::new(StatusCode::BAD_REQUEST, message)
    }

    /// 404: no such session, player or resource.
    pub fn not_found(message: impl Into<String>) -> Self {
        Self::new(StatusCode::NOT_FOUND, message)
    }

    /// 401: missing or wrong password.
    #[must_use]
    pub fn unauthorized() -> Self {
        Self::new(StatusCode::UNAUTHORIZED, "Missing or wrong Authorization")
    }

    /// 500: the engine failed.
    pub fn internal(message: impl Into<String>) -> Self {
        Self::new(StatusCode::INTERNAL_SERVER_ERROR, message)
    }

    fn body(&self, path: &str) -> ErrorBody {
        ErrorBody {
            timestamp: now_ms(),
            status: self.status.as_u16(),
            error: self.status.canonical_reason().unwrap_or("Error").to_owned(),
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
        let mut response = (self.status, Json(self.body(""))).into_response();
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
        if status.is_server_error() {
            tracing::warn!(%method, path = %logged, %status, message = %error.message, "request failed");
        } else {
            tracing::debug!(%method, path = %logged, %status, "request rejected");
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

/// `Query<T>` whose rejection is a 400 [`ApiError`].
pub(crate) struct QueryArgs<T>(pub T);

impl<S: Send + Sync, T: DeserializeOwned> FromRequestParts<S> for QueryArgs<T> {
    type Rejection = ApiError;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, ApiError> {
        match Query::<T>::from_request_parts(parts, state).await {
            Ok(Query(value)) => Ok(Self(value)),
            Err(rejection) => Err(ApiError::bad_request(rejection.body_text())),
        }
    }
}

/// A request path as logs show it: a session id (it resumes the session) becomes its tag.
fn loggable(path: &str) -> String {
    match path.strip_prefix("/v1/sessions/") {
        Some(rest) => {
            let (id, tail) = rest.split_once('/').map_or((rest, ""), |(id, tail)| (id, tail));
            let tail = if tail.is_empty() { String::new() } else { format!("/{tail}") };
            format!("/v1/sessions/{}{tail}", crate::session::tag(id))
        }
        None => path.to_owned(),
    }
}
