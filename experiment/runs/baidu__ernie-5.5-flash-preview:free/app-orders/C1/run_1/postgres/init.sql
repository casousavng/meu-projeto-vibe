-- Runs once, on first initialisation of the data directory.
-- Each service gets its own database; table names never collide.
CREATE DATABASE orders;
CREATE DATABASE inventory;
