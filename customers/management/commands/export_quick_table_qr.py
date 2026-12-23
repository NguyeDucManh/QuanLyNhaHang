import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from customers.table_qr import qr_image, qr_origin, usable_tables
from .verify_local_database import require_main_local_database


class Command(BaseCommand):
    help = 'Export current table QR images for the local Cloudflare Quick Tunnel.'

    def handle(self, *args, **options):
        require_main_local_database()
        host = settings.TUNNEL_HOST or ''
        origin = qr_origin()
        if not re.fullmatch(r'[a-z0-9-]+\.trycloudflare\.com', host) or origin != f'https://{host}':
            raise CommandError('Expected the active Cloudflare Quick hostname and matching QR origin.')

        tables = list(usable_tables().filter(qr_token__isnull=False).order_by('code', 'pk'))
        if not tables:
            raise CommandError('No active tables with QR tokens.')

        directory = Path(settings.BASE_DIR) / 'artifacts'
        directory.mkdir(exist_ok=True)
        archive = directory / 'table-qr-current.zip'
        with NamedTemporaryFile(dir=directory, suffix='.tmp', delete=False) as pending:
            temporary = Path(pending.name)
        try:
            with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as bundle:
                bundle.writestr('tunnel.json', json.dumps({
                    'origin': origin, 'table_count': len(tables),
                }, indent=2))
                for table in tables:
                    label = re.sub(r'[^a-zA-Z0-9_-]', '_', table.code)
                    image = qr_image(table)
                    if image.status_code != 200:
                        raise CommandError(f'Could not generate QR for table {table.code}.')
                    bundle.writestr(f'{label}-{table.pk}.png', image.content)
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
        self.stdout.write(f'QR images exported: {len(tables)} (artifacts/table-qr-current.zip)')
