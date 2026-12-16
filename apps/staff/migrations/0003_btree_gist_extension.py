# PER-02: the absence exclusion constraint compares staff_member (a bigint) with "=" inside a
# GiST index, which needs the btree_gist extension. btree_gist is a trusted extension
# (PostgreSQL 13+): the database owner can create it.

from django.contrib.postgres.operations import BtreeGistExtension
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0002_document_duplicate_message'),
    ]

    operations = [
        BtreeGistExtension(),
    ]
