from django.core.management.base import BaseCommand, CommandError
from portal.models import PriceReviewBatch
from portal.price_sync import sync_source,finish_batch
from portal.report_archive import prune_expired


class Command(BaseCommand):
    help = 'Fetch supplier price proposals. --due respects each source schedule.'

    def add_arguments(self, parser):
        parser.add_argument('--source', choices=['denapanel','premstore'])
        parser.add_argument('--due', action='store_true')

    def handle(self, *args, **options):
        failed = False
        batch=PriceReviewBatch.objects.create(kind='scheduled' if options['due'] else 'manual')
        for source in ([options['source']] if options['source'] else ['denapanel','premstore']):
            try:
                self.stdout.write(f'{source}: {sync_source(source,due_only=options["due"],batch=batch)}')
            except Exception:
                failed = True
                self.stderr.write(f'{source}: sync failed; inspect source settings and server logs.')
        finish_batch(batch)
        prune_expired()
        if failed:
            raise CommandError('One or more supplier checks failed; current product prices were not blindly overwritten.')
