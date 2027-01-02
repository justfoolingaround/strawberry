//! The REST routes of protocol v2.

use std::sync::Arc;

use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::StatusCode;
use axum::http::header::CONTENT_TYPE;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Extension, Json, Router, middleware};
use straw_protocol::{
    MediaInfo, NodeInfo, ProbeRequest, RefreshResponse, Session, SessionId, SessionUpdate, SkipRequest, SkipResponse,
    Stats, StillRequest, Subtitles, TrackRequest, VERSION,
};

use crate::AppState;
use crate::access::Access;
use crate::admission::Demand;
use crate::auth::{Clients, require_client};
use crate::client::{Client, Slot, Turn};
use crate::error::{ApiError, JsonBody, finish_errors, tag};
use crate::socket;

/// The largest session update: a 16 MiB subtitle file in base64, and the rest.
const MAX_UPDATE: usize = 24 << 20;
/// How long a session's id may be; long enough at least that two clients' never meet.
const ID_LENGTH: std::ops::RangeInclusive<usize> = 16..=64;

type App = State<Arc<AppState>>;
type Asking = Extension<Arc<Client>>;

pub(crate) fn router(app: Arc<AppState>, clients: Clients) -> Router {
    let session = "/v2/sessions/{session}";
    Router::new()
        .route("/v2/events", get(socket::upgrade))
        .route("/v2/node", get(node))
        .route("/v2/drain", post(drain))
        .route("/v2/stats", get(stats))
        .route("/v2/probe", post(probe))
        .route("/v2/still", post(still))
        .route("/v2/sessions", get(list))
        .route(session, put(create).get(show).patch(update).delete(end).layer(DefaultBodyLimit::max(MAX_UPDATE)))
        .route(&format!("{session}/skip"), post(skip))
        .route(&format!("{session}/refresh"), post(refresh))
        .route(&format!("{session}/preview"), get(preview))
        .fallback(async || ApiError::not_found("there is no such address"))
        .layer(middleware::from_fn_with_state(clients, require_client))
        // For whoever watches over the node: nothing but whether it lives and takes sessions.
        .route("/healthz", get(async || "ok"))
        .route("/readyz", get(ready))
        .with_state(app)
        .layer(middleware::from_fn(finish_errors))
}

async fn ready(State(app): App) -> (StatusCode, &'static str) {
    if app.draining() { (StatusCode::SERVICE_UNAVAILABLE, "draining") } else { (StatusCode::OK, "ready") }
}

async fn node(State(app): App, Extension(client): Asking) -> Json<NodeInfo> {
    let engine = app.engine.info();
    Json(NodeInfo {
        version: VERSION.to_owned(),
        id: app.id.clone(),
        build: app.config.build.clone(),
        ffmpeg: engine.ffmpeg,
        codecs: engine.codecs,
        device: engine.device,
        sessions: app.clients.all().map(|c| c.count()).sum::<usize>() as u32,
        load: app.ledger.load(),
        capacity: app.config.capacity,
        draining: app.draining(),
        uptime_ms: app.started.elapsed().as_millis() as u64,
        client: client.spec.info(),
    })
}

async fn drain(State(app): App, Extension(client): Asking) -> Result<StatusCode, ApiError> {
    if !client.spec.operator {
        return Err(ApiError::forbidden("this client may not drain the node"));
    }
    tracing::info!(client = %client.spec.name, "asked to drain");
    app.stop.drain.cancel();
    Ok(StatusCode::ACCEPTED)
}

async fn stats(State(app): App, Extension(client): Asking) -> Json<Stats> {
    Json(app.stats(&client))
}

async fn list(Extension(client): Asking) -> Json<Vec<Session>> {
    Json(client.snapshots())
}

async fn show(Extension(client): Asking, Path(id): Path<SessionId>) -> Result<Json<Session>, ApiError> {
    Ok(Json(client.slot(&id)?.player.snapshot()))
}

fn check_track(field: &str, track: &TrackRequest) -> Result<(), ApiError> {
    if !track.start.is_finite() || track.start < 0.0 {
        return Err(ApiError::bad_request(format!("{field}.start must be a non-negative number")));
    }
    if track.subtitles.as_ref().is_some_and(|s| !s.offset.is_finite()) {
        return Err(ApiError::bad_request(format!("{field}.subtitles.offset must be a number")));
    }
    Ok(())
}

fn check_subtitles(subtitles: &Subtitles) -> Result<(), ApiError> {
    let file = subtitles.data.is_some() && subtitles.format.is_some();
    if file == subtitles.stream.is_some() || subtitles.data.is_some() != subtitles.format.is_some() {
        return Err(ApiError::bad_request("subtitles are either data with its format, or a stream"));
    }
    if !subtitles.offset.is_finite() {
        return Err(ApiError::bad_request("the subtitles' offset must be a number"));
    }
    Ok(())
}

/// Rejects values no engine can act on, before a session is made.
fn check_update(update: &SessionUpdate) -> Result<(), ApiError> {
    if let Some(Some(track)) = &update.track {
        check_track("track", track)?;
        if let Some(subtitles) = &track.subtitles {
            check_subtitles(subtitles)?;
        }
    }
    if let Some(Some(subtitles)) = &update.subtitles {
        check_subtitles(subtitles)?;
    }
    if update.track.is_some() && update.subtitles.is_some() {
        return Err(ApiError::bad_request("a new track's subtitles go in the track"));
    }
    if let Some(Some(stall)) = &update.stall {
        check_track("stall", stall)?;
    }
    if update.position.is_some_and(|p| !p.is_finite() || p < 0.0) {
        return Err(ApiError::bad_request("position must be a non-negative number"));
    }
    if update.plan.is_some_and(|p| p.width == 0 || p.height == 0 || p.fps == 0 || p.bitrate == 0) {
        return Err(ApiError::bad_request("plan values must be positive"));
    }
    Ok(())
}

/// Runs `work` to its end even if the client hangs up: half a command would leave the session
/// in a state nobody asked for.
async fn whole<T: Send + 'static>(
    work: impl Future<Output = Result<T, ApiError>> + Send + 'static,
) -> Result<T, ApiError> {
    tokio::spawn(work).await.map_err(|_| ApiError::internal("the command failed"))?
}

impl AppState {
    fn access<'a>(&'a self, client: &'a Client, schemes: &'a [&'a str]) -> Access<'a> {
        Access { client: &client.spec, roots: &self.config.media_roots, schemes }
    }

    /// Carries `update` out in `turn`, if its stream fits on the machine.
    async fn apply(
        &self,
        client: &Client,
        id: &SessionId,
        slot: &Slot,
        turn: &mut Turn,
        mut update: SessionUpdate,
    ) -> Result<Session, ApiError> {
        self.access(client, self.engine.schemes()).update(&mut update).await?;
        // Only what was changed, never the Discord session, endpoints, tokens or addresses.
        tracing::info!(
            client = %client.spec.name,
            session = %tag(id.as_str()),
            voice = update.voice.is_some(),
            stream = update.stream.as_ref().map(|s| s.codec).map(|c| format!("{c:?}")),
            plan = ?update.plan,
            track = ?update.track.as_ref().map(|t| t.as_ref().map(|t| t.id.as_str())),
            source = ?update.track.as_ref().and_then(Option::as_ref).map(|t| straw_protocol::redact_url(&t.url)),
            position = ?update.position,
            paused = ?update.paused,
            stall = ?update.stall.as_ref().map(Option::is_some),
            preview = ?update.preview,
            subtitles = ?update.subtitles,
            "session update"
        );
        let demand = turn.demand.after(&update);
        if demand != turn.demand
            && let Some(cost) = self.cost(demand)
        {
            self.ledger.reserve(&client.spec, id, cost, self.config.capacity)?;
        }
        if let Err(refused) = slot.player.update(update).await {
            self.ledger.set(&client.spec, id, self.cost(turn.demand));
            return Err(refused);
        }
        turn.demand = demand;
        let session = slot.player.snapshot();
        client.announce(&session);
        Ok(session)
    }

    /// What `demand` needs of the machine; nothing known is nothing counted. None: no stream.
    fn cost(&self, demand: Demand) -> Option<f64> {
        demand.codec.map(|codec| self.engine.cost(codec, demand.plan).unwrap_or(0.0))
    }

    /// Ends a session that was taken from its client.
    pub(crate) async fn end(&self, client: &Client, id: &SessionId, slot: &Slot) {
        slot.end().await;
        self.ledger.set(&client.spec, id, None);
        tracing::info!(client = %client.spec.name, session = %tag(id.as_str()), "session ended");
    }
}

async fn create(
    State(app): App,
    Extension(client): Asking,
    Path(id): Path<SessionId>,
    JsonBody(update): JsonBody<SessionUpdate>,
) -> Result<(StatusCode, Json<Session>), ApiError> {
    let known = |b: u8| b.is_ascii_alphanumeric() || b == b'-' || b == b'_';
    if !ID_LENGTH.contains(&id.as_str().len()) || !id.as_str().bytes().all(known) {
        return Err(ApiError::bad_request("a session's id is 16 to 64 letters, digits, - and _"));
    }
    check_update(&update)?;
    if app.draining() {
        return Err(ApiError::draining("this node is stopping and takes no new sessions"));
    }
    whole(async move {
        let (slot, mut turn) = client.create(&id, app.engine.as_ref())?;
        tracing::info!(client = %client.spec.name, session = %tag(id.as_str()), "session created");
        match app.apply(&client, &id, &slot, &mut turn, update).await {
            Ok(session) => Ok((StatusCode::CREATED, Json(session))),
            Err(refused) => {
                drop(turn);
                client.remove(&id);
                app.end(&client, &id, &slot).await;
                Err(refused)
            }
        }
    })
    .await
}

async fn update(
    State(app): App,
    Extension(client): Asking,
    Path(id): Path<SessionId>,
    JsonBody(update): JsonBody<SessionUpdate>,
) -> Result<Json<Session>, ApiError> {
    check_update(&update)?;
    whole(async move {
        let slot = client.slot(&id)?;
        let mut turn = slot.command().await?;
        app.apply(&client, &id, &slot, &mut turn, update).await.map(Json)
    })
    .await
}

async fn end(State(app): App, Extension(client): Asking, Path(id): Path<SessionId>) -> Result<StatusCode, ApiError> {
    whole(async move {
        // Ending a session that is already gone succeeds.
        if let Some(slot) = client.remove(&id) {
            app.end(&client, &id, &slot).await;
        }
        Ok(StatusCode::NO_CONTENT)
    })
    .await
}

async fn skip(
    Extension(client): Asking,
    Path(id): Path<SessionId>,
    JsonBody(request): JsonBody<SkipRequest>,
) -> Result<Json<SkipResponse>, ApiError> {
    if !request.seconds.is_finite() {
        return Err(ApiError::bad_request("seconds must be a number"));
    }
    whole(async move {
        let slot = client.slot(&id)?;
        let _turn = slot.command().await?;
        let position = slot.player.skip(request.seconds).await?;
        client.announce(&slot.player.snapshot());
        Ok(Json(SkipResponse { position }))
    })
    .await
}

async fn refresh(Extension(client): Asking, Path(id): Path<SessionId>) -> Result<Json<RefreshResponse>, ApiError> {
    whole(async move {
        let slot = client.slot(&id)?;
        let _turn = slot.command().await?;
        let position = slot.player.refresh().await?;
        client.announce(&slot.player.snapshot());
        Ok(Json(RefreshResponse { position }))
    })
    .await
}

fn jpeg(bytes: bytes::Bytes) -> Response {
    ([(CONTENT_TYPE, "image/jpeg")], bytes).into_response()
}

async fn preview(Extension(client): Asking, Path(id): Path<SessionId>) -> Result<Response, ApiError> {
    let picture = client.slot(&id)?.player.preview();
    picture.map(jpeg).ok_or_else(|| ApiError::not_found("there is no preview yet"))
}

async fn probe(
    State(app): App,
    Extension(client): Asking,
    JsonBody(mut request): JsonBody<ProbeRequest>,
) -> Result<Json<MediaInfo>, ApiError> {
    request.url = app.access(&client, app.engine.schemes()).source(&request.url).await?;
    app.engine.probe(request).await.map(Json)
}

async fn still(
    State(app): App,
    Extension(client): Asking,
    JsonBody(mut request): JsonBody<StillRequest>,
) -> Result<Response, ApiError> {
    if !request.at.is_finite() || request.at < 0.0 {
        return Err(ApiError::bad_request("at must be finite and non-negative"));
    }
    if !(16..=1920).contains(&request.max_width) {
        return Err(ApiError::bad_request("maxWidth must be within 16..=1920"));
    }
    request.url = app.access(&client, app.engine.schemes()).source(&request.url).await?;
    app.engine.still(request).await.map(jpeg)
}
