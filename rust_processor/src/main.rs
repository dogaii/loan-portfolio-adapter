use std::io::{self, BufRead, Write};

use rust_processor::processor::process_record;
use rust_processor::protocol::InputRecord;

fn main() -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();

    let mut output = stdout.lock();

    for (index, line) in stdin.lock().lines().enumerate() {
        let line = line?;

        let record: InputRecord = serde_json::from_str(&line).map_err(|_| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                format!("INVALID_INPUT_RECORD at line {}", index + 1),
            )
        })?;

        let result = process_record(record);

        let json = serde_json::to_string(&result).map_err(io::Error::other)?;

        writeln!(output, "{json}")?;
        output.flush()?;
    }

    Ok(())
}
