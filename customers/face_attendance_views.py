from django.http import JsonResponse
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_GET, require_POST
from .ai.face.runtime import face_api
from .rbac import role_required
from .face_attendance_service import secure_punch


def public_config():
    from django.conf import settings
    return {'configured': True, 'mode': 'FACE_ONLY', 'require_liveness': settings.FACEID_REQUIRE_LIVENESS,
            'simulation_enabled': settings.DEBUG and not settings.ON_RENDER}


@face_api
@role_required('STAFF', 'MANAGER', 'ADMIN')
@require_POST
def simulation_verify(request):
    """Real identity preview only; the demonstration clock lives in browser memory."""
    if not public_config()['simulation_enabled']:
        return JsonResponse({'error': 'Mô phỏng chỉ có trong development/test.'}, status=404)
    from .final_views import self_test_face
    response = self_test_face(request)
    if response.status_code == 200:
        import json
        body = json.loads(response.content)
        body.update(simulation=True, attendance_written=False)
        return JsonResponse(body)
    return response


@face_api
@role_required('STAFF', 'MANAGER', 'ADMIN')
@require_GET
def attendance_status(request):
    from .attendance_status import attendance_context,punch_state
    state = attendance_context(request.user)
    response = JsonResponse({'config': public_config(), 'schedule_status': state['schedule_status'],
        'schedule_reason': state['schedule_reason'], 'schedules': [
            {'id': row.pk, 'label': f'{timezone.localtime(row.start_at):%d/%m/%Y %H:%M} · {row.shift.name}',**punch_state(row)}
            for row in state['schedules']], 'next_shift':f"{timezone.localtime(state['next_schedule'].start_at):%d/%m/%Y %H:%M} · {state['next_schedule'].shift.name}" if state['next_schedule'] else None})
    response['Vary'] = 'Cookie'
    return response


@face_api
@role_required('STAFF', 'MANAGER', 'ADMIN')
@require_POST
def attendance(request):
    from .ai_phase_views import payload
    try:
        data = payload(request)
        if 'location' in data:
            raise ValidationError('Chấm công chỉ nhận khuôn mặt và ca làm; cập nhật lại trang để tiếp tục.')
        result, evidence = secure_punch(actor=request.user, schedule_id=int(data.get('schedule')),
            action=data.get('action'), frames=data.get('frames'), challenge_id=data.get('challenge'))
    except ValidationError as error:
        return JsonResponse({'error': ' '.join(error.messages)}, status=400)
    except (ValueError, TypeError) as error:
        return JsonResponse({'error': str(error)}, status=400)
    return JsonResponse({'message': 'Đã chấm công vào ca.' if data.get('action')=='in' else 'Đã chấm công ra ca.', 'attendance_id': result.pk,
        'mode': 'FACE_ONLY', 'face': evidence['face'], 'timestamp': timezone.now().isoformat(),'check_in_time':result.check_in_time.isoformat() if result.check_in_time else None,'check_out_time':result.check_out_time.isoformat() if result.check_out_time else None,'worked_hours':float(result.working_hours)})
