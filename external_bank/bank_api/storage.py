from bank_api.csv_reader import iter_csv_records
from bank_api.models import RawRecord


BATCH_SIZE = 1000


def store_records(snapshot, binary_file, kind):
    if snapshot.version is not None:
        raise ValueError("Published snapshots cannot be modified")

    batch = []
    total_count = 0

    for row_number, data in iter_csv_records(
        binary_file,
        snapshot.portfolio.loan_type,
        kind
    ):
        batch.append(
            RawRecord(
                snapshot=snapshot,
                kind=kind,
                row_number=row_number,
                data=data
            )
        )

        total_count += 1

        if len(batch) >= BATCH_SIZE:
            RawRecord.objects.bulk_create(
                batch,
                batch_size=BATCH_SIZE
            )
            batch.clear()

    if batch:
        RawRecord.objects.bulk_create(
            batch,
            batch_size=BATCH_SIZE
        )

    return total_count