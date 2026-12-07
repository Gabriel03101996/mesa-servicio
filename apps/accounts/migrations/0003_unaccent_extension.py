# USR-06: accent-blind search by name or email uses PostgreSQL's unaccent extension.
# unaccent is a trusted extension (PostgreSQL 13+): the database owner can create it.

from django.contrib.postgres.operations import UnaccentExtension
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0002_user_role_entities'),
    ]

    operations = [
        UnaccentExtension(),
    ]
