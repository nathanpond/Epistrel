"""Routers aggregated for `create_app`.

``public_router`` holds the routes invariant 4 exempts from the service credential: ``/health``
and ``/metrics`` (#74), which a ``worker``-mode process serves too (#71). ``signed_router`` holds
the one route that takes the credential or a valid signed URL, ``GET /media/{id}/content``
(#107), which ``create_app`` includes with that guard in ``api`` and ``all`` modes only.
Everything else goes on ``router``, which ``create_app`` includes with the credential and
principal dependencies; that includes the ``/admin`` operator router.
"""

from fastapi import APIRouter

from epistrel.api.routes import (
    admin,
    amendments,
    backfill,
    catalog_characters,
    catalog_images,
    catalog_scenarios,
    certifications,
    clock,
    directives,
    engine_profiles,
    entities,
    feedback,
    feedback_reports,
    health,
    history,
    image_jobs,
    image_prompts,
    image_usage,
    inspect,
    media,
    memories,
    operations,
    personas,
    places,
    predicates,
    principals,
    purposes,
    reconciliation,
    respond,
    retrieval,
    rewrites,
    scene,
    scheduled_events,
    state_proposals,
    states,
    stories,
    story_images,
    story_profile,
    story_rating,
    story_texts,
    subject_images,
    timeline,
)
from epistrel.api.routes.admin import providers as admin_providers
from epistrel.observability import metrics

public_router = APIRouter()
public_router.include_router(health.router)
public_router.include_router(metrics.router)

router = APIRouter()
router.include_router(stories.router)
router.include_router(history.router)
router.include_router(respond.router)
router.include_router(story_texts.router)
router.include_router(memories.router)
router.include_router(predicates.router)
router.include_router(scene.router)
router.include_router(inspect.router)
router.include_router(retrieval.router)
router.include_router(timeline.router)
router.include_router(operations.router)
router.include_router(operations.story_router)
router.include_router(catalog_characters.router)
router.include_router(catalog_scenarios.router)
router.include_router(catalog_images.characters)
router.include_router(catalog_images.scenarios)
router.include_router(subject_images.router)
router.include_router(media.router)
router.include_router(image_jobs.router)
router.include_router(image_prompts.router)
router.include_router(purposes.router)
router.include_router(purposes.story_router)  # #826
router.include_router(story_images.router)
router.include_router(image_usage.story_router)  # #269
router.include_router(image_usage.characters)
router.include_router(image_usage.scenarios)
router.include_router(engine_profiles.router)
router.include_router(certifications.router)
router.include_router(personas.router)
router.include_router(principals.router)
router.include_router(story_profile.router)
router.include_router(backfill.router)
router.include_router(rewrites.router)
router.include_router(entities.router)
router.include_router(places.router)  # #943
router.include_router(directives.router)
router.include_router(amendments.router)
router.include_router(story_rating.router)
router.include_router(clock.router)
router.include_router(scheduled_events.router)
router.include_router(admin_providers.story_router)
router.include_router(states.router)
router.include_router(state_proposals.router)
router.include_router(reconciliation.router)
router.include_router(feedback.router)
router.include_router(feedback_reports.router)
router.include_router(admin.router)

signed_router = APIRouter()
signed_router.include_router(media.content_router)

__all__ = ["public_router", "router", "signed_router"]
