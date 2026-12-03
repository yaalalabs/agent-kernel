-- The read-only role Agent Kernel reads usage with. Agentgateway creates its tables on startup, after this
-- script has run, so SELECT is granted on every table the agentgateway role creates from now on.
CREATE ROLE ak_reader LOGIN PASSWORD 'ak_reader';
GRANT CONNECT ON DATABASE agentgateway TO ak_reader;
GRANT USAGE ON SCHEMA public TO ak_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE agentgateway IN SCHEMA public GRANT SELECT ON TABLES TO ak_reader;
