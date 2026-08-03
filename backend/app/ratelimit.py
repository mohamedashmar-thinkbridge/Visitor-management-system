from slowapi import Limiter
from slowapi.util import get_remote_address

# ponytail: one limiter, applied only to /auth/login. Rate limiting everything
# is a middleware framework; rate limiting the credential endpoint is the part
# that actually matters.
limiter = Limiter(key_func=get_remote_address)
