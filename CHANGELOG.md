# Changelog — RAG engine

## Unreleased
- Logs now carry `severity`, so Cloud Logging, alerts and Error Reporting can see rag-engine errors. Before this every line was `DEFAULT`, however bad. Unhandled exceptions also log their stack trace now. Chat behaviour is unchanged.
