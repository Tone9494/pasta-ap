"""Scheduling intervals for PASTA workers and synchronization requests.

Keep durations as timedeltas for datetime arithmetic and PostgreSQL parameters.
Convert to seconds at monotonic clock, sleep and wait boundaries.
"""

from datetime import timedelta


# Tracker refresh

# Allow the tracker to populate a newly generated room.
REFRESH_AFTER_GENERATION = timedelta(minutes=2)
# Allow sent checks to reach the tracker before reopening unconfirmed releases.
REFRESH_AFTER_RELEASE = timedelta(minutes=4)
# Stages 0 through 4 match the persisted no-change counter. Keep both short stages.
REFRESH_INTERVALS = (
    timedelta(minutes=4),
    timedelta(minutes=4),
    timedelta(minutes=8),
    timedelta(minutes=16),
    timedelta(minutes=30),
)
# Age of the latest activity that qualifies a room for the daily stage.
REFRESH_INACTIVE_THRESHOLD = timedelta(hours=24)
# Time between checks in the daily stage.
REFRESH_INACTIVE_INTERVAL = timedelta(hours=24)
# Check for rooms that still need an initial automatic deadline.
REFRESH_PLANNING_INTERVAL = timedelta(minutes=1)
# Minimum retry delay. Longer regular intervals still apply.
REFRESH_ERROR_RETRY = timedelta(minutes=5)


# Cheesy synchronization

# Minimum time since the last successful sync for active rooms.
CHEESY_READY_INTERVAL = timedelta(hours=6)
# Inactive rooms need less frequent claim updates.
CHEESY_STALE_INTERVAL = timedelta(hours=24)
# Shared cooldown across administrators and management pages in one room.
CHEESY_ADMIN_INTERVAL = timedelta(minutes=15)
# Pause scheduled and admin-open requests after failure. Manual retries remain available.
CHEESY_FAILURE_PAUSE = timedelta(minutes=30)
# Rebuild the list of due rooms at this cadence.
CHEESY_PLANNING_INTERVAL = timedelta(minutes=1)
# Space automatic requests when multiple linked rooms are due.
CHEESY_AUTO_GAP = timedelta(seconds=5)


# Worker polling and supervision

# Main worker cadence for periodic tasks and idle queue checks.
MAIN_POLL_INTERVAL = timedelta(seconds=2)
# Lower bound for custom main worker polling to avoid busy waiting.
MAIN_MIN_POLL_INTERVAL = timedelta(milliseconds=100)
# Idle wait for pending uploads.
GENERATOR_POLL_INTERVAL = timedelta(seconds=2)
# Idle wait for requested Cheesy jobs.
CHEESY_POLL_INTERVAL = timedelta(seconds=2)
# Check for interrupted generation between jobs.
GENERATOR_RECOVERY_INTERVAL = timedelta(minutes=1)
# Allow uploads to finish before treating missing files as an interruption.
GENERATOR_STALE_THRESHOLD = timedelta(minutes=10)
# Retry acquiring a worker's PostgreSQL session lock.
WORKER_LOCK_RETRY = timedelta(seconds=2)
# Check whether each supervised child is still running.
HELPER_MONITOR_INTERVAL = timedelta(seconds=1)


# Failure recovery

# Defer cleanup of a failed room while other rooms proceed.
CLEANUP_RETRY_DELAY = timedelta(minutes=1)
# Defer failed release processing or a failed release queue read.
RELEASE_RETRY_DELAY = timedelta(minutes=1)
# Exponential retry base after a generator deadlock.
GENERATOR_DEADLOCK_BASE = timedelta(seconds=1)
# Maximum random addition to the generator retry delay.
GENERATOR_DEADLOCK_JITTER = timedelta(milliseconds=500)
# Exponential retry base for a cached Cheesy write after lock contention.
CHEESY_WRITE_RETRY_BASE = timedelta(milliseconds=100)
# Reconnect after database connection loss, repeating the final delay.
DATABASE_RECONNECT_DELAYS = tuple(timedelta(seconds=s) for s in (2, 5, 10, 20, 30, 60))
# Reset reconnect backoff after this much stable operation.
DATABASE_RECONNECT_RESET = timedelta(minutes=1)
# Restart unexpectedly exited helpers, repeating the final delay.
HELPER_RESTART_DELAYS = tuple(timedelta(seconds=s) for s in (5, 10, 20, 40, 60))
# Reset restart backoff after a stable helper run.
HELPER_RESTART_RESET = timedelta(minutes=5)
