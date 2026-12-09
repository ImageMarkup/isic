from django.db import models
from django.db.models.constraints import CheckConstraint
from django.db.models.expressions import F
from django.db.models.query_utils import Q
from django_extensions.db.models import TimeStampedModel


class GaMetrics(TimeStampedModel):
    class Meta(TimeStampedModel.Meta):
        constraints = [
            CheckConstraint(
                name="range_end_gt_range_start", condition=Q(range_start__lt=F("range_end"))
            )
        ]

    range_start = models.DateTimeField()
    range_end = models.DateTimeField()
    # this number can be greater than the sum of sessions_per_country because
    # there are certain number of sessions where the country is unknown.
    num_sessions = models.PositiveIntegerField()
    sessions_per_country = models.JSONField()
