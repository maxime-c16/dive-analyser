#!/usr/bin/env python3
"""Smoke-test anonymous guest routing and account gates without a share secret."""
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    base = sys.argv[1].rstrip('/')
    opener = build_opener(NoRedirect)
    checks = [
        ('/share/0', 200),
        ('/claim', 200),
        # Public claim API (GET on a POST-only route: 405 proves it is past the gate).
        ('/api/v1/deposits/claim/peek', 405),
        ('/api/v1/deposits/claim/redeem', 405),
        ('/api/v1/deposits/pending', 401),
        # Invitation links and email reaction pills: public page + token-in-body calls.
        ('/invite', 200),
        ('/react', 200),
        ('/api/v1/auth/invite/peek', 405),
        ('/api/v1/auth/register-invite', 405),
        ('/api/v1/email-actions/reaction', 405),
        ('/api/v1/email-actions/interest', 405),
        ('/api/v1/shared-dives/0/social', 404),
        # Shared sessions: guest page/API reuse the /share/ and shared-dives
        # rules; the B2 hook is public but signature-checked (GET = 405, or
        # 404 while the feature is off).
        ('/share/session/0', 200),
        ('/api/v1/shared-dives/sessions/0/video', 404),
        # Photos Shortcut: public prefix, the backend rejects an unknown link.
        ('/api/v1/photos-autosave/shortcut/dph_not-a-link', 404),
        ('/api/v1/photos-autosave/pending', 401),
        ('/shortcuts/Dive%20Analyser%20Photos.shortcut', 200),
        # Any other page: the app shell, whose router asks to sign in.
        ('/', 200),
        ('/share-not-public/0', 200),
        ('/dives?clip=0&scope=all', 200),
        ('/api/v1/dives', 401),
        ('/api/v1/shared-dives-not-public/0', 401),
        ('/docs', 404),
        ('/adminer/', 404),
    ]
    for path, expected in checks:
        try:
            response = opener.open(base + path, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            assert response.code == expected, (path, response.code, expected)
            if path in ('/share/0', '/invite', '/react', '/', '/share-not-public/0', '/dives?clip=0&scope=all'):
                assert b'<html' in response.read().lower(), path + ' must load the SPA'
        print(f'{path}: {expected}')


if __name__ == '__main__':
    main()
