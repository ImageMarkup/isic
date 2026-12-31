from django.core.exceptions import ValidationError
from django.urls.base import reverse
import pytest

from isic.studies.forms import parse_user_identifiers
from isic.studies.models import Study
from isic.studies.tests.factories import QuestionFactory


@pytest.mark.django_db
def test_parse_user_identifiers_ignores_unverified_emails(
    user_factory, email_address_factory, faker
):
    invitee = user_factory()
    attacker = user_factory()
    email_address_factory(user=attacker, email=invitee.email, verified=False, primary=False)

    assert parse_user_identifiers(invitee.email) == [invitee.pk]

    unclaimed = email_address_factory(
        user=attacker, email=faker.email(), verified=False, primary=False
    )
    with pytest.raises(ValidationError, match="hash ID"):
        parse_user_identifiers(unclaimed.email)


@pytest.mark.django_db
def test_create_study(
    user,
    authenticated_client,
    collection_factory,
    image_factory,
    django_capture_on_commit_callbacks,
) -> None:
    collection = collection_factory(creator=user)
    collection.images.set([image_factory(public=True) for _ in range(10)])
    question = QuestionFactory.create()

    with django_capture_on_commit_callbacks(execute=True):
        authenticated_client.post(
            reverse("studies/study-create"),
            {
                "name": "foobar",
                "description": "-",
                "collection": collection.pk,
                "attribution": "some institution",
                "annotators": user.profile.hash_id,
                "public": False,
                "official-INITIAL_FORMS": 0,
                "official-TOTAL_FORMS": 1,
                "official-MAX_NUM_FORMS": "",
                "official-0-question_id": question.pk,
                "official-0-required": True,
                "custom-INITIAL_FORMS": 0,
                "custom-TOTAL_FORMS": 1,
                "custom-MAX_NUM_FORMS": "",
                "custom-0-prompt": "A Custom Question",
                "custom-0-question_type": "select",
                "custom-0-choices": "choice1\nchoice2",
                "custom-0-required": True,
            },
        )
    assert Study.objects.count() == 1
    study = Study.objects.first()
    assert study
    assert study.name == "foobar"
    assert study.description == "-"
    assert study.collection == collection
    assert study.attribution == "some institution"
    assert not study.public
    assert study.questions.count() == 2
    assert study.tasks.count() == 10


@pytest.mark.django_db
def test_create_study_requires_collection_ownership(
    user, authenticated_client, collection_factory, image_factory
):
    collection = collection_factory(public=True)
    collection.images.set([image_factory(public=True)])
    question = QuestionFactory.create()

    r = authenticated_client.post(
        reverse("studies/study-create"),
        {
            "name": "foobar",
            "description": "-",
            "collection": collection.pk,
            "attribution": "some institution",
            "annotators": user.profile.hash_id,
            "public": False,
            "official-INITIAL_FORMS": 0,
            "official-TOTAL_FORMS": 1,
            "official-MAX_NUM_FORMS": "",
            "official-0-question_id": question.pk,
            "official-0-required": True,
            "custom-INITIAL_FORMS": 0,
            "custom-TOTAL_FORMS": 0,
            "custom-MAX_NUM_FORMS": "",
        },
    )

    assert r.status_code == 200
    assert "collection" in r.context["base_form"].errors
    assert Study.objects.count() == 0
    collection.refresh_from_db()
    assert not collection.locked
