from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property

from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Count, Max, QuerySet
from django.shortcuts import render

from isic.core.models import Collection
from isic.core.permissions import get_visible_objects
from isic.ingest.models import Accession, Cohort, Contributor
from isic.ingest.models.accession import AccessionState


@dataclass(frozen=True)
class Segment:
    state: AccessionState
    count: int
    pct: int


@dataclass(frozen=True)
class Uploader:
    user: User | None
    label: str
    count: int
    is_you: bool


@dataclass
class CohortSummary:
    cohort: Cohort
    can_view: bool
    collection_visible: bool = False
    total: int = 0
    latest_upload: datetime | None = None
    counts: Counter[str] = field(default_factory=Counter)
    uploaders: list[Uploader] = field(default_factory=list)

    @property
    def last_active(self) -> datetime:
        return self.latest_upload or self.cohort.created

    @cached_property
    def segments(self) -> list[Segment]:
        segments = []
        for state in AccessionState:
            count = self.counts[state.value]
            if count:
                segments.append(Segment(state, count, round(count / self.total * 100)))
        return segments


@dataclass
class ContributorSummary:
    contributor: Contributor
    is_owner: bool
    can_view: bool
    cohorts: list[CohortSummary]

    @property
    def last_active(self) -> datetime:
        return max(summary.last_active for summary in self.cohorts)


def _uploaders(
    user: User, cohort: Cohort, uploader_stats: list[dict], users: dict
) -> list[Uploader]:
    """Who uploaded a cohort: the user, named colleagues, and ISIC staff lumped together as None."""
    if not uploader_stats:
        return []
    counts: Counter[User | None] = Counter()
    for stats in uploader_stats:
        uploader = users[stats["creator_id"]]
        is_colleague = uploader in cohort.contributor.owners.all()
        if uploader != user and uploader.is_staff and not is_colleague:
            uploader = None
        counts[uploader] += stats["total"]
    you = Uploader(user, "You", counts.pop(user, 0), is_you=True)
    others = [
        Uploader(u, "ISIC staff" if u is None else u.get_full_name() or u.email, n, is_you=False)
        for u, n in counts.most_common()
    ]
    return [you, *others]


def _group_by_contributor(
    summaries: list[CohortSummary], is_owner: bool, viewable_contributor_ids: set[int]
) -> list[ContributorSummary]:
    groups: dict[int, ContributorSummary] = {}
    for summary in summaries:
        contributor = summary.cohort.contributor
        if contributor.pk not in groups:
            groups[contributor.pk] = ContributorSummary(
                contributor=contributor,
                is_owner=is_owner,
                can_view=contributor.pk in viewable_contributor_ids,
                cohorts=[],
            )
        groups[contributor.pk].cohorts.append(summary)
    for entry in groups.values():
        entry.cohorts.sort(key=lambda summary: summary.last_active, reverse=True)
    return sorted(groups.values(), key=lambda entry: entry.last_active, reverse=True)


def _uploader_stats_by_cohort(accessions: QuerySet[Accession]) -> dict[int, list[dict]]:
    """Count accessions per cohort and uploader, in total and per state."""
    by_cohort: dict[int, list[dict]] = defaultdict(list)
    for stats in accessions.values("cohort_id", "creator_id").annotate(
        total=Count("pk"),
        latest_upload=Max("created"),
        **{state.value: Count("pk", filter=state.filter) for state in AccessionState},
    ):
        by_cohort[stats["cohort_id"]].append(stats)
    return by_cohort


def _summarize(
    cohort: Cohort, uploader_stats: list[dict], *, can_view: bool, collection_visible: bool
) -> CohortSummary:
    return CohortSummary(
        cohort=cohort,
        can_view=can_view,
        collection_visible=collection_visible,
        total=sum(stats["total"] for stats in uploader_stats),
        latest_upload=max((stats["latest_upload"] for stats in uploader_stats), default=None),
        counts=Counter(
            {
                state.value: sum(stats[state.value] for stats in uploader_stats)
                for state in AccessionState
            }
        ),
    )


@login_required
def my_contributions(request):
    owned_cohorts = list(
        Cohort.objects.filter(contributor__owners=request.user)
        .select_related("contributor")
        .prefetch_related("contributor__owners")
    )
    # uploading into a cohort grants a permanent view of its summary here, independent of
    # ingest.view_cohort, which also gates uploading and would be too broad to widen.
    other_contributed_cohorts = list(
        Cohort.objects.filter(
            pk__in=Accession.objects.filter(creator=request.user).values("cohort_id").distinct()
        )
        .exclude(contributor__owners=request.user)
        .select_related("contributor")
    )
    cohorts = owned_cohorts + other_contributed_cohorts

    viewable_cohort_ids = set(
        get_visible_objects(
            request.user,
            "ingest.view_cohort",
            Cohort.objects.filter(pk__in=[c.pk for c in cohorts]),
        ).values_list("pk", flat=True)
    )
    viewable_contributor_ids = set(
        get_visible_objects(
            request.user,
            "ingest.view_contributor",
            Contributor.objects.filter(pk__in={c.contributor_id for c in cohorts}),
        ).values_list("pk", flat=True)
    )
    viewable_collection_ids = set(
        get_visible_objects(
            request.user,
            "core.view_collection",
            Collection.objects.filter(pk__in={c.collection_id for c in cohorts if c.collection_id}),
        ).values_list("pk", flat=True)
    )

    # owned cohorts count everyone's uploads, the others only count the user's own
    owned_cohort_stats = _uploader_stats_by_cohort(
        Accession.objects.filter(cohort__in=owned_cohorts)
    )
    other_contributed_cohort_stats = _uploader_stats_by_cohort(
        Accession.objects.filter(cohort__in=other_contributed_cohorts, creator=request.user)
    )
    uploaders = User.objects.in_bulk(
        {
            stats["creator_id"]
            for cohort_stats in owned_cohort_stats.values()
            for stats in cohort_stats
        }
    )

    owned_cohort_summaries = []
    for cohort in owned_cohorts:
        uploader_stats = owned_cohort_stats.get(cohort.pk, [])
        summary = _summarize(
            cohort,
            uploader_stats,
            can_view=cohort.pk in viewable_cohort_ids,
            collection_visible=cohort.collection_id in viewable_collection_ids,
        )
        summary.uploaders = _uploaders(request.user, cohort, uploader_stats, uploaders)
        owned_cohort_summaries.append(summary)
    other_contributed_cohort_summaries = [
        _summarize(
            cohort,
            other_contributed_cohort_stats.get(cohort.pk, []),
            can_view=cohort.pk in viewable_cohort_ids,
            collection_visible=cohort.collection_id in viewable_collection_ids,
        )
        for cohort in other_contributed_cohorts
    ]

    summaries = owned_cohort_summaries + other_contributed_cohort_summaries
    totals = sum((summary.counts for summary in summaries), Counter())
    totals["all"] = sum(summary.total for summary in summaries)
    totals["mine"] = sum(
        uploader.count
        for summary in owned_cohort_summaries
        for uploader in summary.uploaders
        if uploader.is_you
    ) + sum(summary.total for summary in other_contributed_cohort_summaries)
    totals["in_flight"] = totals["all"] - sum(
        totals[state.value] for state in AccessionState if state.terminal
    )

    return render(
        request,
        "ingest/my_contributions.html",
        {
            "owned_contributors": _group_by_contributor(
                owned_cohort_summaries,
                is_owner=True,
                viewable_contributor_ids=viewable_contributor_ids,
            ),
            "other_contributors": _group_by_contributor(
                other_contributed_cohort_summaries,
                is_owner=False,
                viewable_contributor_ids=viewable_contributor_ids,
            ),
            "totals": totals,
            "num_cohorts": len(summaries),
        },
    )
