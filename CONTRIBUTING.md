# Contribuir

¡Las mejoras, nuevas herramientas del sistema y soporte para otros escritorios o idiomas son bienvenidas!

## Entorno de desarrollo

```bash
uv sync --python 3.12
uv run ruff check .
uv run pytest -v
```

## Buenas prácticas

- No incluyas secretos, certificados (`certs/`), logs (`logs/`) ni archivos `.env` en tus commits.
- Cualquier nueva herramienta que modifique estado del sistema debe pasar por `SecurityPolicy` / `PendingActionStore` cuando `SHELL_CONFIRM_DESTRUCTIVE=true`.
- Añade pruebas unitarias en `tests/` para nuevas reglas de seguridad o herramientas.
