#!/bin/bash
# First start only: a second database, next to Superset's own, for the application.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'CREATE DATABASE nl2sql_app'
