"""
Session engine: Django's cache sessions, with an update that cannot bring back a deleted session.

Django's cache backend updates a session in two steps: it checks that the key exists, then
writes it. A session deleted between the two (a sign-out, or the inactivity timeout ending
it, on any application instance) is written back by the request that was still running,
and the old cookie works again.

Here an update is one Redis/Valkey command, `SET ... XX`, which writes only if the key still
exists. A session that has been deleted stays deleted, whichever instance deleted it and
whatever was running at the time. The request that tried to save it gets Django's usual
`SessionInterrupted` (400), as it would if the session had gone before it was loaded.
"""

from asgiref.sync import sync_to_async
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.cache import SessionStore as CacheSessionStore
from django.core.cache.backends.redis import RedisCache


class SessionStore(CacheSessionStore):
    def save(self, must_create=False):
        if self.session_key is None or must_create or not isinstance(self._cache, RedisCache):
            # Creating already uses SET ... NX, which is atomic.
            return super().save(must_create=must_create)

        key = self._cache.make_and_validate_key(self.cache_key)
        timeout = self._cache.get_backend_timeout(self.get_expiry_age())
        client = self._cache._cache.get_client(key, write=True)
        if timeout == 0:
            # An expiry age of zero means the session has already expired.
            client.delete(key)
            raise UpdateError
        value = self._cache._cache._serializer.dumps(self._get_session(no_load=False))
        if not client.set(key, value, ex=timeout, xx=True):
            raise UpdateError

    async def asave(self, must_create=False):
        return await sync_to_async(self.save)(must_create=must_create)
