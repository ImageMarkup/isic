from django.urls import reverse
import pytest

from isic.ingest.models.accession import AccessionState


@pytest.mark.django_db
def test_my_contributions_requires_login(client, authenticated_client):
    r = client.get(reverse("ingest/my-contributions"))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("ingest/my-contributions"))
    assert r.status_code == 200
    assert r.context["owned_contributors"] == []
    assert r.context["other_contributors"] == []


@pytest.mark.django_db
def test_my_contributions_splits_owned_contributors_from_uploads_elsewhere(
    authenticated_client,
    user,
    user_factory,
    contributor_factory,
    cohort_factory,
    accession_factory,
):
    colleague = user_factory(is_staff=False)
    staff = user_factory(is_staff=True)
    own_contributor = contributor_factory(owners=[user, colleague])
    own_cohort = cohort_factory(contributor=own_contributor)
    accession_factory.create_batch(3, cohort=own_cohort, creator=user)
    accession_factory.create_batch(2, cohort=own_cohort, creator=colleague)
    accession_factory(cohort=own_cohort, creator=staff)

    other_cohort = cohort_factory()
    accession_factory(cohort=other_cohort, creator=user)
    accession_factory.create_batch(3, cohort=other_cohort)

    r = authenticated_client.get(reverse("ingest/my-contributions"))
    assert r.status_code == 200

    assert len(r.context["owned_contributors"]) == 1
    owned = r.context["owned_contributors"][0]
    assert owned.contributor == own_contributor
    assert owned.is_owner
    assert len(owned.cohorts) == 1
    summary = owned.cohorts[0]
    assert summary.cohort == own_cohort
    assert summary.total == 6
    assert summary.can_view
    assert [(u.label, u.count) for u in summary.uploaders] == [
        ("You", 3),
        (colleague.get_full_name(), 2),
        ("ISIC staff", 1),
    ]

    assert len(r.context["other_contributors"]) == 1
    other = r.context["other_contributors"][0]
    assert other.contributor == other_cohort.contributor
    assert not other.is_owner
    assert len(other.cohorts) == 1
    summary = other.cohorts[0]
    assert summary.total == 1
    assert not summary.can_view
    assert summary.uploaders == []

    assert r.context["totals"]["all"] == 7
    assert r.context["totals"]["mine"] == 4


@pytest.mark.django_db
def test_my_contributions_counts_by_state(authenticated_client, user, cohort, accessions_by_state):
    cohort.contributor.owners.add(user)

    r = authenticated_client.get(reverse("ingest/my-contributions"))
    assert r.status_code == 200

    assert len(r.context["owned_contributors"]) == 1
    owned = r.context["owned_contributors"][0]
    assert len(owned.cohorts) == 1
    summary = owned.cohorts[0]
    assert summary.total == len(accessions_by_state)
    assert summary.counts == {state.value: 1 for state in AccessionState}
    assert len(summary.segments) == len(AccessionState)
    # skipped, failed and published are terminal, so they are not in flight
    assert r.context["totals"]["in_flight"] == len(accessions_by_state) - 3
