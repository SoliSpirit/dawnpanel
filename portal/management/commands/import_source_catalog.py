import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from portal.models import Audit, Category, SourceProduct
from portal.source_catalog import catalogue_rows
from portal.source_drafts import create_draft


class Command(BaseCommand):
    help = 'Validate a supplier snapshot and optionally create unpublished product drafts.'

    def add_arguments(self, parser):
        parser.add_argument('file', type=Path, nargs='?')
        parser.add_argument('--source', choices=['denapanel','premstore'])
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--publish', action='store_true',
                            help='Explicitly publish newly imported available items on website only.')

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            if bool(options['source']) == bool(options['file']):
                raise ValueError('Supply either a snapshot file or --source.')
            if options['source']:
                from portal.supplier_clients import fetch_catalogue
                rows = fetch_catalogue(options['source'])
            else:
                with options['file'].open(encoding='utf-8') as source:
                    rows = catalogue_rows(json.load(source))
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise CommandError('Invalid supplier snapshot: ' + str(error)) from error
        if not rows:
            raise CommandError('The supplier snapshot is empty.')
        self.stdout.write(f'Validated {len(rows)} supplier items.')
        if options['publish'] and not options['apply']:
            raise CommandError('--publish requires --apply.')
        if not options['apply']:
            self.stdout.write('Preview only; nothing was changed.')
            return
        created = skipped = 0
        for row in rows:
            if SourceProduct.objects.filter(source=row['source'], external_id=row['external_id']).exists():
                skipped += 1
                continue
            category=Category.objects.filter(name=row['category']).order_by('pk').first()
            if category is None:
                category=Category.objects.create(name=row['category'])
            product,_=create_draft(row,category)
            if options['publish'] and row['available'] and row['platform'] != 'telegram':
                product.is_active=True
                product.show_on_website=True
                product.full_clean()
                product.save(update_fields=['is_active','show_on_website'])
            created += 1
        mode='website products (unavailable items kept hidden)' if options['publish'] else 'unpublished drafts'
        Audit.objects.create(action='source.catalog.import',object_ref=options['source'] or 'snapshot',
            details={'created':created,'skipped':skipped,'publish':options['publish']})
        self.stdout.write(f'Created {created} {mode}; skipped {skipped} previously imported items.')
