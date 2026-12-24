from datetime import timedelta
from time import time
from unittest.mock import patch

from django.test import override_settings
from django.utils.timezone import now

from axes.handlers.proxy import AxesProxyHandler
from axes.tiers import LockoutTier
from tests.base import AxesTestCase

DATABASE_HANDLER = "axes.handlers.database.AxesDatabaseHandler"
CACHE_HANDLER = "axes.handlers.cache.AxesCacheHandler"


class TierLockoutTests:
    """
    Log in at different times and check when each lockout tier ends.
    """

    def setUp(self):
        super().setUp()
        AxesProxyHandler.get_implementation(force=True)

    def login_after(self, wait, password_is_valid):
        with (
            patch("axes.handlers.proxy.now", return_value=now() + wait),
            patch("django.utils.timezone.now", return_value=now() + wait),
            patch("time.time", return_value=time() + wait.total_seconds()),
        ):
            return self.login(
                is_valid_username=True, is_valid_password=password_is_valid
            ).status_code

    def fail(self, times, wait=timedelta()):
        return [self.login_after(wait, False) for _ in range(times)]

    def succeed(self, wait=timedelta()):
        return self.login_after(wait, True)

    def test_locks_out_at_first_tier(self):
        self.assertEqual(self.fail(3), [200, 200, 429])
        self.assertEqual(self.succeed(), 429)

    def test_first_tier_is_still_active_before_cooloff(self):
        self.fail(3)
        self.assertEqual(self.succeed(timedelta(minutes=14)), 429)

    def test_first_tier_ends_after_cooloff(self):
        self.fail(3)
        self.assertEqual(self.succeed(timedelta(minutes=16)), 302)

    def test_second_tier_outlasts_first_cooloff(self):
        self.fail(6)
        self.assertEqual(self.succeed(timedelta(minutes=16)), 429)

    def test_second_tier_ends_after_cooloff(self):
        self.fail(6)
        self.assertEqual(self.succeed(timedelta(minutes=121)), 302)

    def test_failures_after_first_tier_reach_second_tier(self):
        self.fail(3)
        self.assertEqual(self.fail(1, timedelta(minutes=16)), [429])
        self.fail(2, timedelta(minutes=16))
        self.assertEqual(self.succeed(timedelta(minutes=40)), 429)

    def test_failures_below_first_tier_do_not_lock_out(self):
        self.fail(2)
        self.assertEqual(self.succeed(), 302)

    def test_reset_ends_lockout(self):
        self.fail(3)
        AxesProxyHandler.reset_attempts(ip_address=self.ip_address)
        self.assertEqual(self.succeed(), 302)


TIERS = [
    LockoutTier(failures=3, cooloff=timedelta(minutes=15)),
    LockoutTier(failures=6, cooloff=timedelta(hours=2)),
]


@override_settings(
    AXES_HANDLER=DATABASE_HANDLER, AXES_LOCKOUT_TIERS=TIERS, AXES_COOLOFF_TIME=None
)
class DatabaseTierLockoutTestCase(TierLockoutTests, AxesTestCase):
    pass


@override_settings(
    AXES_HANDLER=DATABASE_HANDLER,
    AXES_LOCKOUT_TIERS=TIERS,
    AXES_COOLOFF_TIME=None,
    AXES_USE_ATTEMPT_EXPIRATION=True,
)
class DatabaseExpirationTierLockoutTestCase(TierLockoutTests, AxesTestCase):
    pass


@override_settings(
    AXES_HANDLER=CACHE_HANDLER, AXES_LOCKOUT_TIERS=TIERS, AXES_COOLOFF_TIME=None
)
class CacheTierLockoutTestCase(TierLockoutTests, AxesTestCase):
    def test_parallel_login_is_locked_out_during_failure(self):
        self.fail(2)
        cache = AxesProxyHandler.get_implementation().cache
        touch = cache.touch
        parallel_logins = []

        def login_during_touch(*args, **kwargs):
            if not parallel_logins:
                parallel_logins.append(None)
                parallel_logins[0] = self.succeed()
            return touch(*args, **kwargs)

        with patch.object(cache, "touch", side_effect=login_during_touch):
            self.fail(1)

        self.assertEqual(parallel_logins, [429])
