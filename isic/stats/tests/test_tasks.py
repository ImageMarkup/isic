import pathlib

from faker import Faker
import pytest

from isic.stats.models import GaMetrics
from isic.stats.tasks import (
    GoogleAnalyticsReportResult,
    collect_google_analytics_metrics_task,
)

fake = Faker()

data_dir = pathlib.Path(__file__).parent / "data"


@pytest.mark.django_db
def test_collect_google_analytics_task(mocker, settings):
    # only have one VIEW_ID, otherwise the counts will be multiplied
    settings.ISIC_GOOGLE_ANALYTICS_PROPERTY_IDS = ["just_one"]

    mocker.patch("isic.stats.tasks._get_analytics_client", mocker.MagicMock)
    mocker.patch(
        "isic.stats.tasks._get_google_analytics_report",
        return_value=GoogleAnalyticsReportResult(
            num_sessions=10,
            sessions_per_country={
                "US": 3,
                "CA": 5,
            },
        ),
    )

    collect_google_analytics_metrics_task()

    assert GaMetrics.objects.count() == 1
    ga_metrics = GaMetrics.objects.get()
    assert ga_metrics.num_sessions == 10
    assert ga_metrics.sessions_per_country == [
        {
            "country_name": "United States",
            "country_numeric": "840",
            "country_alpha_2": "US",
            "sessions": 3,
        },
        {
            "country_name": "Canada",
            "country_numeric": "124",
            "country_alpha_2": "CA",
            "sessions": 5,
        },
    ]
