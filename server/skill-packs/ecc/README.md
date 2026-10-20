# Instantánea ECC para revisión de procedencia

Origen: https://github.com/affaan-m/ECC
Commit: `5af4395e5c52643b7f5ecc716079cd253504b354`.

Los archivos `*.source.txt` son copias exactas de datos revisados. No se ejecutan, instalan,
interpretan como hooks ni incorporan directamente a prompts. El runtime lee únicamente
las dos guías seleccionadas y `LICENSE.source.txt` para verificar sus hashes; los demás
archivos documentan exclusiones. Las adaptaciones están en `mad_api/ecc_adapter.py`.

Copyright (c) 2026 Affaan Mustafa. Se conserva el aviso MIT completo en `LICENSE.source.txt`.
Revisión y hashes: `docs/ecc-review-2026-10-19.md` en la raíz del repositorio MAD.

Para servir la instantánea en Docker se copia a `/app/skill-packs/ecc`; la opción permanece
apagada y sin ruta configurada por defecto. No se debe sustituir contenido por versiones
de `main` sin una nueva revisión de procedencia y adaptación.
