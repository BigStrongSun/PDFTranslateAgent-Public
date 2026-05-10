## Summary

- What changed?
- Why?

## Testing

Please paste the commands and key outputs:

```bash
python -m unittest discover -s tests -v
python -m app.debug_tools.diagnose --profile quick --skip-llm-check
```

If you tested with local vLLM, include:

```bash
python -m app.debug_tools.diagnose --profile quick --base-url http://127.0.0.1:5000/v1
```

## Contract / API Impact

- [ ] No public contract change
- [ ] Changed MCP tool schema/response
- [ ] Changed script CLI flags

## Docs

- [ ] README updated (if needed)
- [ ] `docs/USAGE_AND_ACCESS.md` updated (if needed)
- [ ] `CONTRIBUTING.md` updated (if needed)
