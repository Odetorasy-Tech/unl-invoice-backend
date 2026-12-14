"""
Create an app user (MFA is set up by the user at first login).

    python manage.py create_user someone@uniterm.com --first Ada --last Obi
Prompts for the password so it never lands in shell history.
"""
import getpass

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from api.lib.passwords import hash_password
from api.models import AppUser


class Command(BaseCommand):
    help = "Create an app user"

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--first", default="")
        parser.add_argument("--last", default="")
        parser.add_argument("--position", default="")
        parser.add_argument("--role", default="ADMIN", choices=["VIEWER", "PREPARER", "APPROVER", "ADMIN"])

    def handle(self, *args, **o):
        email = o["email"].strip().lower()
        if AppUser.objects.filter(email=email).exists():
            raise CommandError(f"{email} already exists")
        pw = getpass.getpass("Password: ")
        if len(pw) < 8 or pw != getpass.getpass("Again: "):
            raise CommandError("Passwords must match and be at least 8 characters")
        now = timezone.now()
        AppUser.objects.create(
            email=email,
            first_name=o["first"] or None,
            last_name=o["last"] or None,
            position=o["position"] or None,
            role=o["role"],
            password_hash=hash_password(pw),
            created_at=now,
            updated_at=now,
        )
        self.stdout.write(self.style.SUCCESS(f"Created {email}"))
