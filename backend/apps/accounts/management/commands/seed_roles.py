from django.core.management.base import BaseCommand, CommandError

from apps.accounts.services import seed_default_roles
from apps.tenancy.models import Organization


class Command(BaseCommand):
    help = "Create the default roles for an organization (safe to re-run)."

    def add_arguments(self, parser):
        parser.add_argument("org_slug")

    def handle(self, *args, **options):
        try:
            organization = Organization.objects.get(slug=options["org_slug"])
        except Organization.DoesNotExist:
            raise CommandError(
                f"No organization with slug '{options['org_slug']}'.")
        for name, role in seed_default_roles(organization).items():
            self.stdout.write(
                f"{name}: {role.permissions.count()} permissions")
