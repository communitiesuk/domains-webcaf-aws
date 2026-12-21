"""
Session engine: Django's cache sessions, with updates that are safe when requests overlap.

Django's cache backend updates a session in two steps: it checks that the key exists, then
writes what the request loaded. Requests for one session can overlap, on one application
instance or several, and then:

- A session deleted between the two steps (a sign-out, or the inactivity timeout ending it)
  is written back by the request that was still running, and the old cookie works again.
- A request that loaded the session before a renewal, and saves after it, writes back the
  older activity time, so the inactivity deadline moves backwards.
- A request that decides the session has timed out, from the copy it loaded, deletes a
  session that another request has renewed since.

Here an update and the timeout's delete are each one Redis/Valkey transaction on the session's
key (WATCH, then MULTI ... EXEC). If the key changes in between, the transaction is not applied
and is tried again from what is stored now. So:

- A session that has been deleted stays deleted. The request that tried to save it gets
  Django's usual `SessionInterrupted` (400), as it would if the session had gone before it
  was loaded.
- The last activity time only moves forward: a save keeps the later of the stored time and
  its own.
- The timeout deletes a session only if what is stored has timed out.

Loading is also stricter than Django's: a store that cannot be reached is an error, not a
missing session, so an outage does not sign anyone out.
"""

from asgiref.sync import sync_to_async
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.cache import SessionStore as CacheSessionStore
from django.core.cache.backends.redis import RedisCache

# When the session was last used, as set by webcaf.session. The one value a save never moves back.
LAST_ACTIVITY_SESSION_KEY = "last_activity"


def later_of(stored, own):
    """The later of two activity times, either of which may be missing."""
    if stored is None or own is None:
        return own if stored is None else stored
    return max(stored, own)


class SessionStore(CacheSessionStore):
    def load(self):
        """
        Load the session. Django treats any error from the cache as "no such session", which
        during a brief store outage tells a signed-in person they are signed out and deletes
        their cookie. An outage is not a sign-out: let it fail as a server error, and the
        person's session is still there when the store answers again.
        """
        redis = self._redis()
        if redis is None:
            return super().load()
        key, client, serializer = redis
        stored = client.get(key)  # a connection error or timeout is raised, not hidden
        if stored is not None:
            try:
                return serializer.loads(stored)
            except Exception:
                # Something that is not a session is stored under the key: treat as no session.
                pass
        self._session_key = None
        return {}

    def _redis(self):
        """The stored key, the client that writes it and the serializer, or None without Redis/Valkey."""
        if not isinstance(self._cache, RedisCache):
            return None
        key = self._cache.make_and_validate_key(self.cache_key)
        backend = self._cache._cache
        return key, backend.get_client(key, write=True), backend._serializer

    def save(self, must_create=False):
        redis = None if self.session_key is None or must_create else self._redis()
        if redis is None:
            # Creating already uses SET ... NX, which is atomic.
            return super().save(must_create=must_create)

        key, client, serializer = redis
        timeout = self._cache.get_backend_timeout(self.get_expiry_age())
        if timeout == 0:
            # An expiry age of zero means the session has already expired.
            client.delete(key)
            raise UpdateError
        data = self._get_session(no_load=False)

        def update(pipe):
            stored = pipe.get(key)
            if stored is None:
                raise UpdateError
            latest = later_of(
                serializer.loads(stored).get(LAST_ACTIVITY_SESSION_KEY), data.get(LAST_ACTIVITY_SESSION_KEY)
            )
            if latest is not None:
                data[LAST_ACTIVITY_SESSION_KEY] = latest
            pipe.multi()
            pipe.set(key, serializer.dumps(data), ex=timeout)

        client.transaction(update, key)

    async def asave(self, must_create=False):
        return await sync_to_async(self.save)(must_create=must_create)

    def delete_if_idle_since(self, cutoff):
        """
        Delete the stored session unless its last activity is after `cutoff`.

        Returns True when the session is gone, deleted here or already. Returns False when
        the stored session has been active since: another request renewed it after this one
        loaded its copy, so it must not be ended.
        """
        if self.session_key is None:
            return True
        redis = self._redis()
        if redis is None:
            stored = self._cache.get(self.cache_key)
            if stored is not None and (stored.get(LAST_ACTIVITY_SESSION_KEY) or 0) > cutoff:
                return False
            self._cache.delete(self.cache_key)
            return True

        key, client, serializer = redis

        def delete(pipe):
            stored = pipe.get(key)
            if stored is None:
                return True
            if (serializer.loads(stored).get(LAST_ACTIVITY_SESSION_KEY) or 0) > cutoff:
                return False
            pipe.multi()
            pipe.delete(key)
            return True

        return client.transaction(delete, key, value_from_callable=True)

    def reload(self):
        """Replace this request's copy of the session with what is stored now."""
        self._session_cache = self.load()
        self.modified = False
