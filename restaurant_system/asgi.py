"""
ASGI config for restaurant_system project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'restaurant_system.settings')

django_application = get_asgi_application()

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from customers.routing import websocket_urlpatterns
from django.conf import settings
from .local_tunnel import LocalTunnel
from customers.login_workspace import WebsocketLoginWorkspace, WorkspacePaths, cookie_names

application = ProtocolTypeRouter({
    'http': django_application,
    'websocket': AllowedHostsOriginValidator(AuthMiddlewareStack(WebsocketLoginWorkspace(URLRouter(websocket_urlpatterns)))),
})
application = WorkspacePaths(application)
if settings.TUNNEL_HOST:
    private_cookies = [settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME]
    for namespace in ('admin', 'staff', 'customer'):
        private_cookies.extend(cookie_names(namespace).values())
    application = LocalTunnel(application, settings.TUNNEL_HOST, private_cookies)
