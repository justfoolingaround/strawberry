//! Who is asking: the client whose token a request carries.

use std::collections::HashMap;
use std::sync::Arc;

use axum::extract::{Request, State};
use axum::http::header::AUTHORIZATION;
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};

use crate::client::Client;
use crate::clients::hash;
use crate::error::ApiError;

const SCHEME: &str = "bearer ";

/// The node's clients by the hash of their tokens. Found by hash, a wrong token tells nothing
/// by how long it took to refuse.
#[derive(Clone)]
pub(crate) struct Clients(Arc<HashMap<String, Arc<Client>>>);

impl Clients {
    pub(crate) fn new(clients: impl Iterator<Item = Arc<Client>>) -> Self {
        Self(Arc::new(clients.map(|c| (c.spec.token_sha256.clone(), c)).collect()))
    }

    pub(crate) fn all(&self) -> impl Iterator<Item = &Arc<Client>> {
        self.0.values()
    }

    fn of(&self, request: &Request) -> Option<&Arc<Client>> {
        let value = request.headers().get(AUTHORIZATION)?.as_bytes();
        let (scheme, token) = value.split_at_checked(SCHEME.len())?;
        scheme.eq_ignore_ascii_case(SCHEME.as_bytes()).then(|| self.0.get(&hash(token)))?
    }
}

/// Middleware: 401 unless `Authorization: Bearer` carries a client's token; handlers get the
/// client as an extension. Never logs what was given.
pub(crate) async fn require_client(State(clients): State<Clients>, mut request: Request, next: Next) -> Response {
    let Some(client) = clients.of(&request).cloned() else {
        return ApiError::unauthorized().into_response();
    };
    request.extensions_mut().insert(client);
    next.run(request).await
}
