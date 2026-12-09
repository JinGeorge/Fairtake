-- Runs once, when the Postgres volume is first created.
-- A separate database for tests, so they never touch development data.
CREATE DATABASE fairtake_test OWNER fairtake;
