//! JSON backend: the compact wire form of the schema.

use crate::error::{Error, Result};
use crate::ir::Schema;
use crate::wire;

/// Emit the JSON IR for a schema.
pub fn emit(schema: &Schema) -> Result<String> {
    let wire = wire::to_wire(schema);
    serde_json::to_string_pretty(&wire)
        .map_err(|err| Error::new(format!("cannot serialize schema to JSON: {err}")))
}
