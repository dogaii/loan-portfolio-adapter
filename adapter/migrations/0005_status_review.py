import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adapter", "0004_warehouse"),
    ]

    operations = [
        migrations.CreateModel(
            name="StatusReview",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("row_number", models.PositiveBigIntegerField()),
                ("field", models.CharField(max_length=24)),
                ("source", models.CharField(max_length=40, null=True)),
                ("code", models.CharField(max_length=8)),
                ("outcome", models.CharField(max_length=20)),
                ("origin", models.CharField(max_length=12)),
                ("policy", models.CharField(max_length=80)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("cache_key", models.CharField(max_length=40, null=True)),
                (
                    "run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="status_reviews",
                        to="adapter.syncrun",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(fields=["run", "-id"], name="review_by_run"),
                    models.Index(
                        condition=models.Q(("cache_key__isnull", False)),
                        fields=["policy", "-created_at"],
                        name="review_fresh_candidates",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("run", "field", "row_number"), name="one_review_per_status"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("code__in", ["ACTIVE", "CLOSED", "UNKNOWN"]),
                                ("field", "loan_status_code"),
                            ),
                            models.Q(
                                ("code__in", ["OPEN", "PAID", "UNKNOWN"]),
                                ("field", "installment_status"),
                            ),
                            _connector="OR",
                        ),
                        name="review_field_code",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("outcome", "mapped"),
                                ("source__isnull", False),
                                models.Q(("code", "UNKNOWN"), _negated=True),
                            ),
                            models.Q(
                                models.Q(("outcome", "mapped"), _negated=True), ("code", "UNKNOWN")
                            ),
                            _connector="OR",
                        ),
                        name="review_result_consistent",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("cache_key__isnull", True),
                            models.Q(("origin", "model"), ("outcome", "mapped")),
                            _connector="OR",
                        ),
                        name="review_cache_source",
                    ),
                ],
            },
        ),
    ]
