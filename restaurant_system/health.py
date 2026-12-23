"""Minimal health probe and Cloudflare demo readiness."""
from uuid import uuid4

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET

INSTANCE = uuid4().hex


@require_GET
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception:
        return JsonResponse({'status': 'unavailable'}, status=503)
    payload = {'status': 'ok'}
    if settings.TUNNEL_HOST and request.GET.get('readiness') == 'tunnel':
        payload.update(instance=INSTANCE, qr_origin=settings.TABLE_QR_BASE_URL)
    if settings.QUICK_TUNNEL and request.GET.get('readiness') == '1':
        payload.update(instance=INSTANCE, qr_auto_confirm=settings.TABLE_QR_AUTO_CONFIRM,
                       service_dispatch=settings.TABLE_SERVICE_AUTO_DISPATCH,
                       kitchen_automation=settings.KITCHEN_AUTO_COMPLETE,
                       kitchen_seconds=settings.KITCHEN_AUTO_COMPLETE_SECONDS)
    response = JsonResponse(payload)
    response['Cache-Control'] = 'no-store'
    return response
