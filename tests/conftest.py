"""Pytest and Hypothesis configuration shared by every test."""

from hypothesis import HealthCheck, settings

#: Database-backed properties round-trip to PostgreSQL, which blows Hypothesis's
#: default 200ms per-example deadline, and some legitimately need the
#: function-scoped transactional session fixture.
settings.register_profile(
    "project",
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.register_profile("fast", max_examples=25, deadline=None)
settings.load_profile("project")
