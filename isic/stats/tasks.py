from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace

from celery import shared_task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.utils import timezone
import pycountry

from isic.stats.models import GaMetrics

logger = get_task_logger(__name__)

GOOGLE_ANALYTICS_REPORT_TIMEOUT = 30


def _get_analytics_client():
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.oauth2 import service_account

    if settings.ISIC_GOOGLE_API_JSON_KEY is None:
        raise ValueError("ISIC_GOOGLE_API_JSON_KEY is not set.")
    credentials = service_account.Credentials.from_service_account_info(
        settings.ISIC_GOOGLE_API_JSON_KEY
    )
    scoped_credentials = credentials.with_scopes(
        ["https://www.googleapis.com/auth/analytics.readonly"]
    )
    return BetaAnalyticsDataClient(credentials=scoped_credentials)


@dataclass
class GoogleAnalyticsReportResult:
    num_sessions: int
    sessions_per_country: dict[str, int]


def _get_google_analytics_report(client, property_id: str) -> GoogleAnalyticsReportResult:
    from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, RunReportRequest

    results = GoogleAnalyticsReportResult(
        num_sessions=0,
        sessions_per_country=defaultdict(int),
    )

    request = RunReportRequest(
        property=f"properties/{property_id}",
        dimensions=[Dimension(name="countryId")],
        metrics=[Metric(name="sessions")],
        date_ranges=[DateRange(start_date="30daysAgo", end_date="today")],
    )
    response = client.run_report(request, timeout=GOOGLE_ANALYTICS_REPORT_TIMEOUT)

    for row in response.rows:
        country_id, sessions = row.dimension_values[0].value, row.metric_values[0].value
        results.sessions_per_country[country_id] += int(sessions)
        results.num_sessions += int(sessions)

    return results


def _country_from_iso_code(iso_code: str) -> dict:
    country = pycountry.countries.get(alpha_2=iso_code)

    # https://github.com/flyingcircusio/pycountry/issues/70
    if iso_code == "XK":
        country = SimpleNamespace(alpha_2="XK", numeric="383", name="Kosovo")

    if not country:
        raise Exception(f"Unable to find country {iso_code}.")

    return {
        "country_alpha_2": country.alpha_2,
        "country_numeric": country.numeric,
        "country_name": country.name,
    }


@shared_task(
    soft_time_limit=300,
    time_limit=360,
    queue="stats-aggregation",
)
def collect_google_analytics_metrics_task():
    client = _get_analytics_client()
    num_sessions = 0
    sessions_per_country = []
    sessions_per_iso_code: dict[str, int] = defaultdict(int)

    for property_id in settings.ISIC_GOOGLE_ANALYTICS_PROPERTY_IDS:
        results = _get_google_analytics_report(client, property_id)
        num_sessions += results.num_sessions
        for key, value in results.sessions_per_country.items():
            sessions_per_iso_code[key] += value

    for iso_code, sessions in sessions_per_iso_code.items():
        if iso_code not in ["(not set)", ""]:
            sessions_per_country.append({"sessions": sessions, **_country_from_iso_code(iso_code)})

    GaMetrics.objects.create(
        range_start=timezone.now() - timedelta(days=30),
        range_end=timezone.now(),
        num_sessions=num_sessions,
        sessions_per_country=sessions_per_country,
    )
