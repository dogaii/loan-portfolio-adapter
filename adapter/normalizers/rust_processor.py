import json
import subprocess

from pathlib import Path


class RustProcessorError(RuntimeError):
    pass


class RustProcessor:
    MAX_BATCH_SIZE = 1000

    def __init__(self, executable=None, timeout=60):
        project_root = Path(__file__).resolve().parents[2]

        self.executable = Path(executable) if executable else (
            project_root
            / "rust_processor"
            / "target"
            / "release"
            / "rust_processor"
        )

        self.timeout = timeout

    def process_batch(self, records):
        if not records:
            return []

        if len(records) > self.MAX_BATCH_SIZE:
            raise RustProcessorError(
                "Batch size exceeds 1000 records"
            )

        payload = "\n".join(
            json.dumps(
                record,
                ensure_ascii=False,
                allow_nan=False
            )
            for record in records
        ) + "\n"

        try:
            result = subprocess.run(
                [str(self.executable)],
                input=payload,
                capture_output=True,
                encoding="utf-8",
                timeout=self.timeout,
                check=False
            )

        except subprocess.TimeoutExpired as exc:
            raise RustProcessorError(
                "Rust processor timed out"
            ) from exc

        except OSError as exc:
            raise RustProcessorError(
                "Could not start Rust processor"
            ) from exc

        if result.returncode != 0:
            raise RustProcessorError(
                "Rust processor execution failed"
            )

        try:
            outputs = [
                json.loads(line)
                for line in result.stdout.splitlines()
            ]

        except json.JSONDecodeError as exc:
            raise RustProcessorError(
                "Invalid JSON returned by Rust"
            ) from exc

        if len(outputs) != len(records):
            raise RustProcessorError(
                "Input and output record counts differ"
            )

        for source, output in zip(records, outputs):
            if not isinstance(output, dict):
                raise RustProcessorError(
                    "Invalid output structure"
                )

            if output.get("row_number") != source["row_number"]:
                raise RustProcessorError(
                    "Record order mismatch"
                )

            if output.get("status") not in ("VALID", "INVALID"):
                raise RustProcessorError(
                    "Invalid output status"
                )

        return outputs