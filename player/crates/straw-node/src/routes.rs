//! The REST routes of protocol v1.

use std::sync::Arc;

use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::StatusCode;
use axum::http::header::CONTENT_TYPE;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, patch, post};
use axum::{Json, Router, middleware};
use secrecy::SecretString;
use straw_protocol::{
    GuildId, Info, MediaInfo, Player, PlayerUpdate, PlayerUpdateMessage, PlayerUpdateQuery, ProbeRequest,
    RefreshResponse, ServerMessage, SessionId, SessionInfo, SessionUpdate, SkipRequest, SkipResponse, Stats,
    StillRequest, Subtitles, TrackRequest, VERSION,
};

use crate::AppState;
use crate::auth::require_password;
use crate::error::{ApiError, JsonBody, QueryArgs, finish_errors};
use crate::session::{PlayerSlot, Session};
use crate::socket;

/// The longest resume timeout a client may ask for, in seconds.
const MAX_RESUME_TIMEOUT: f64 = 86_400.0;
/// The largest player update: a 16 MiB subtitle file in base64, and the rest.
const MAX_UPDATE: usize = 24 << 20;

type App = State<Arc<AppState>>;
type PlayerPath = Path<(SessionId, GuildId)>;

pub(crate) fn router(app: Arc<AppState>, password: Arc<SecretString>) -> Router {
    let player = "/v1/sessions/{session}/players/{guild}";
    Router::new()
        .route("/v1/websocket", get(socket::upgrade))
        .route("/v1/info", get(info))
        .route("/v1/probe", post(probe))
        .route("/v1/still", post(still))
        .route("/v1/stats", get(stats))
        .route("/v1/sessions/{session}", patch(update_session))
        .route("/v1/sessions/{session}/players", get(list_players))
        .route(
            player,
            get(get_player).patch(update_player).delete(delete_player).layer(DefaultBodyLimit::max(MAX_UPDATE)),
        )
        .route(&format!("{player}/skip"), post(skip))
        .route(&format!("{player}/refresh"), post(refresh))
        .route(&format!("{player}/preview"), get(preview))
        .fallback(async || ApiError::not_found("No such route"))
        .with_state(app)
        .layer(middleware::from_fn_with_state(password, require_password))
        .layer(middleware::from_fn(finish_errors))
}

impl AppState {
    fn session(&self, id: &SessionId) -> Result<Arc<Session>, ApiError> {
        self.registry.get(id).ok_or_else(|| ApiError::not_found("Session not found"))
    }

    fn slot(&self, id: &SessionId, guild: &GuildId) -> Result<(Arc<Session>, Arc<PlayerSlot>), ApiError> {
        let session = self.session(id)?;
        let slot = session.player(guild).ok_or_else(|| ApiError::not_found("Player not found"))?;
        Ok((session, slot))
    }
}

/// Sends the player's state now, after a command changed it.
fn announce(session: &Session, player: &Player) {
    session.send(ServerMessage::PlayerUpdate(PlayerUpdateMessage {
        guild_id: player.guild_id.clone(),
        state: player.state.clone(),
    }));
}

async fn info(State(app): App) -> Json<Info> {
    let engine = app.engine.info();
    Json(Info {
        version: VERSION.to_owned(),
        build: app.config.build.clone(),
        ffmpeg: engine.ffmpeg,
        codecs: engine.codecs,
        device: engine.device,
    })
}

async fn stats(State(app): App) -> Json<Stats> {
    Json(app.stats())
}

async fn update_session(
    State(app): App,
    Path(id): Path<SessionId>,
    JsonBody(update): JsonBody<SessionUpdate>,
) -> Result<Json<SessionInfo>, ApiError> {
    let session = app.session(&id)?;
    let mut info = session.resume_settings();
    if let Some(timeout) = update.timeout {
        if !(0.0..=MAX_RESUME_TIMEOUT).contains(&timeout) {
            return Err(ApiError::bad_request(format!("timeout must be within 0..={MAX_RESUME_TIMEOUT} seconds")));
        }
        info.timeout = timeout;
    }
    if let Some(resuming) = update.resuming {
        info.resuming = resuming;
    }
    session.set_resume(info);
    tracing::info!(session = %crate::session::tag(id.as_str()), resuming = info.resuming, timeout_s = info.timeout, "resume settings");
    Ok(Json(info))
}

async fn list_players(State(app): App, Path(id): Path<SessionId>) -> Result<Json<Vec<Player>>, ApiError> {
    Ok(Json(app.session(&id)?.snapshots()))
}

async fn get_player(State(app): App, Path((id, guild)): PlayerPath) -> Result<Json<Player>, ApiError> {
    let (_, slot) = app.slot(&id, &guild)?;
    Ok(Json(slot.player.snapshot()))
}

fn check_track(field: &str, track: &TrackRequest) -> Result<(), ApiError> {
    if track.url.is_empty() {
        return Err(ApiError::bad_request(format!("{field}.url is empty")));
    }
    if !track.start.is_finite() || track.start < 0.0 {
        return Err(ApiError::bad_request(format!("{field}.start must be a non-negative number")));
    }
    if track.subtitles.as_ref().is_some_and(|s| !s.offset.is_finite()) {
        return Err(ApiError::bad_request(format!("{field}.subtitles.offset must be a number")));
    }
    Ok(())
}

/// Rejects values no engine can act on, before a player is made.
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

fn check_update(update: &PlayerUpdate) -> Result<(), ApiError> {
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

async fn update_player(
    State(app): App,
    Path((id, guild)): PlayerPath,
    QueryArgs(query): QueryArgs<PlayerUpdateQuery>,
    JsonBody(mut update): JsonBody<PlayerUpdate>,
) -> Result<Json<Player>, ApiError> {
    check_update(&update)?;
    let session = app.session(&id)?;
    let slot = session.player_or_create(&guild, app.engine.as_ref());
    let _turn = slot.command().await?;
    if query.no_replace && matches!(update.track, Some(Some(_))) {
        let current = slot.player.snapshot();
        if current.track.is_some() && !current.state.finished {
            tracing::debug!(session = %crate::session::tag(id.as_str()), %guild, "noReplace: keeping the current track");
            update.track = None;
        }
    }
    // Only what was changed, never the Discord session, endpoints, tokens or addresses.
    tracing::info!(
        session = %crate::session::tag(id.as_str()),
        %guild,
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
        "player update"
    );
    slot.player.update(update).await?;
    let player = slot.player.snapshot();
    announce(&session, &player);
    Ok(Json(player))
}

async fn delete_player(State(app): App, Path((id, guild)): PlayerPath) -> Result<StatusCode, ApiError> {
    let session = app.session(&id)?;
    // Idempotent: deleting a player that is already gone succeeds.
    if let Some(slot) = session.remove_player(&guild) {
        slot.destroy().await;
        tracing::info!(session = %crate::session::tag(id.as_str()), %guild, "player destroyed");
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn skip(
    State(app): App,
    Path((id, guild)): PlayerPath,
    JsonBody(request): JsonBody<SkipRequest>,
) -> Result<Json<SkipResponse>, ApiError> {
    if !request.seconds.is_finite() {
        return Err(ApiError::bad_request("seconds must be a number"));
    }
    let (session, slot) = app.slot(&id, &guild)?;
    let _turn = slot.command().await?;
    let position = slot.player.skip(request.seconds).await?;
    announce(&session, &slot.player.snapshot());
    Ok(Json(SkipResponse { position }))
}

async fn refresh(State(app): App, Path((id, guild)): PlayerPath) -> Result<Json<RefreshResponse>, ApiError> {
    let (session, slot) = app.slot(&id, &guild)?;
    let _turn = slot.command().await?;
    let position = slot.player.refresh().await?;
    announce(&session, &slot.player.snapshot());
    Ok(Json(RefreshResponse { position }))
}

async fn preview(State(app): App, Path((id, guild)): PlayerPath) -> Result<Response, ApiError> {
    let (_, slot) = app.slot(&id, &guild)?;
    let jpeg = slot.player.preview().ok_or_else(|| ApiError::not_found("No preview yet"))?;
    Ok(([(CONTENT_TYPE, "image/jpeg")], jpeg).into_response())
}

fn check_url(url: &str) -> Result<(), ApiError> {
    if url.trim().is_empty() {
        return Err(ApiError::bad_request("url is required"));
    }
    Ok(())
}

async fn probe(State(app): App, JsonBody(request): JsonBody<ProbeRequest>) -> Result<Json<MediaInfo>, ApiError> {
    check_url(&request.url)?;
    app.engine.probe(request).await.map(Json)
}

async fn still(State(app): App, JsonBody(request): JsonBody<StillRequest>) -> Result<Response, ApiError> {
    check_url(&request.url)?;
    if !request.at.is_finite() || request.at < 0.0 {
        return Err(ApiError::bad_request("at must be finite and non-negative"));
    }
    if !(16..=1920).contains(&request.max_width) {
        return Err(ApiError::bad_request("maxWidth must be within 16..=1920"));
    }
    Ok(([(CONTENT_TYPE, "image/jpeg")], app.engine.still(request).await?).into_response())
}
