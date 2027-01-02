//! The committed JSON Schema (`schema/v2.json`) matches the types.
//!
//! On a difference the test rewrites the file and fails: review the diff and commit it, so the
//! Python side can regenerate its models.

use std::path::Path;

#[test]
fn committed_schema_is_current() {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("schema/v2.json");
    let mut current = serde_json::to_string_pretty(&straw_protocol::schema()).expect("schema serializes");
    current.push('\n');
    let committed = std::fs::read_to_string(&path).unwrap_or_default();
    if committed != current {
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(&path, &current).unwrap();
        panic!("{} was out of date and has been rewritten; review and commit it", path.display());
    }
}

#[test]
fn schema_names_every_message() {
    let schema = straw_protocol::schema();
    let defs = schema["$defs"].as_object().unwrap();
    for name in ["ServerMessage", "SessionState", "SessionUpdate", "TrackRequest", "Stats", "NodeInfo", "ErrorBody"] {
        assert!(defs.contains_key(name), "missing {name}");
    }
}
