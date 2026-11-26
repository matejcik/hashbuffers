//! `hashbuffers-codegen`: emit code for a hashbuffers schema.
//!
//! ```text
//! hashbuffers-codegen [--emit json,rust,python,c-sbr] [--out DIR] [--prefix P] SCHEMA.kdl|SCHEMA.json
//! ```

use std::path::PathBuf;
use std::process::ExitCode;

use hashbuffers_build::{Error, Result, Target, emit, emit_c_sbr, parse_file};

const USAGE: &str = "\
usage: hashbuffers-codegen [--emit json,rust,python,c-sbr] [--out DIR] [--prefix P] SCHEMA.kdl|SCHEMA.json

targets: json, rust, python, c-sbr (default: rust)
--prefix P: name prefix for the c-sbr target, e.g. `ex_`";

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("error: {err}");
            ExitCode::FAILURE
        }
    }
}

fn run() -> Result<()> {
    let mut targets = Vec::new();
    let mut out_dir = PathBuf::from(".");
    let mut prefix = String::new();
    let mut schema_path = None;
    let mut args = std::env::args().skip(1);

    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--emit" | "-e" => {
                let value = args.next().ok_or_else(|| {
                    Error::new("`--emit` needs a comma-separated list of targets")
                })?;
                targets.extend(parse_targets(&value)?);
            }
            "--out" | "-o" => {
                out_dir = args
                    .next()
                    .map(PathBuf::from)
                    .ok_or_else(|| Error::new("`--out` needs a directory"))?;
            }
            "--prefix" => {
                prefix = args
                    .next()
                    .ok_or_else(|| Error::new("`--prefix` needs a value"))?;
            }
            "--help" | "-h" => {
                println!("{USAGE}");
                return Ok(());
            }
            other if other.starts_with('-') => {
                return Err(Error::new(format!("unknown option `{other}`\n\n{USAGE}")));
            }
            other => schema_path = Some(PathBuf::from(other)),
        }
    }

    let Some(schema_path) = schema_path else {
        return Err(Error::new(format!("missing schema path\n\n{USAGE}")));
    };
    if targets.is_empty() {
        targets.push(Target::Rust);
    }
    std::fs::create_dir_all(&out_dir)?;

    let schema = parse_file(&schema_path)?;
    let stem = schema_path
        .file_stem()
        .and_then(|stem| stem.to_str())
        .unwrap_or("schema");
    for target in targets {
        let code = if target == Target::CSbr {
            emit_c_sbr(&schema, &prefix)?
        } else {
            emit(&schema, target)?
        };
        let out = out_dir.join(format!("{stem}.{}", target.extension()));
        std::fs::write(&out, code)?;
        println!("{}", out.display());
    }
    Ok(())
}

fn parse_targets(value: &str) -> Result<Vec<Target>> {
    value
        .split(',')
        .map(|name| {
            let name = name.trim();
            Target::parse(name)
                .ok_or_else(|| Error::new(format!("unknown target `{name}`\n\n{USAGE}")))
        })
        .collect()
}
