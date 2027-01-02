//! Subtitles and on-screen text drawn onto decoded pictures.

mod blend;
mod ffi;
mod render;
mod script;
mod srv3;

pub use blend::*;
pub use render::*;
pub use script::*;

/// Failures during script preparation or renderer setup.
#[derive(Debug, thiserror::Error)]
pub enum DrawError {
    /// No compatible libass installation.
    #[error("cannot load libass: {0}")]
    Load(#[from] libloading::Error),
    /// Unsupported ABI.
    #[error("unsupported libass version {0:#x}")]
    Version(i32),
    /// Native initialization failed.
    #[error("libass initialization or track parsing failed")]
    Native,
    /// Script exceeded a resource budget.
    #[error("subtitle resource limit exceeded")]
    Limit,
    /// No lines in the file.
    #[error("there are no subtitles in it")]
    Empty,
    /// Invalid dimensions, buffer or subtitle data.
    #[error("invalid drawing input")]
    Invalid,
}

/// Probe the runtime including renderer initialization.
pub fn available() -> Result<(), DrawError> {
    ffi::Ass::probe()
}
