import base64
import hashlib
import hmac
import json
import re
import time

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def create_jitsi_join_config(live_class, user, moderator):
    domain = settings.LMS_JITSI_DOMAIN
    app_id = settings.LMS_JITSI_APP_ID
    app_secret = settings.LMS_JITSI_APP_SECRET
    if not settings.LMS_JITSI_CONFIGURED:
        raise ImproperlyConfigured('Self-hosted virtual classroom is not configured.')
    if not re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', domain):
        raise ImproperlyConfigured('LMS_JITSI_DOMAIN must be a hostname, optionally with a port.')

    now = int(time.time())
    display_name = user.get_full_name().strip() or user.get_username()
    payload = {
        'aud': 'jitsi',
        'iss': app_id,
        'sub': domain,
        'room': f'daarul-{live_class.room_id.hex}',
        'iat': now,
        'nbf': max(0, int(live_class.starts_at.timestamp()) - 900),
        'exp': int(live_class.ends_at.timestamp()) + 900,
        'context': {
            'user': {
                'id': str(user.pk),
                'name': display_name,
                'email': user.email or '',
                'moderator': moderator,
            },
        },
    }

    def encode_segment(value):
        return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')

    header = encode_segment(json.dumps({'alg': 'HS256', 'typ': 'JWT'}).encode('utf-8'))
    body = encode_segment(json.dumps(payload, separators=(',', ':')).encode('utf-8'))
    signing_input = f'{header}.{body}'.encode('ascii')
    signature = hmac.new(app_secret.encode('utf-8'), signing_input, hashlib.sha256).digest()
    token = f'{header}.{body}.{encode_segment(signature)}'

    return {
        'domain': domain,
        'room_name': payload['room'],
        'token': token,
        'display_name': display_name,
        'moderator': moderator,
    }
