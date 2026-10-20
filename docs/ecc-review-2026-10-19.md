# ECC: procedencia y alcance de la adaptación

Revisión de código y documentos: 2026-10-19. No equivale a validación funcional ni auditoría
completa del repositorio. Fuente: [affaan-m/ECC](https://github.com/affaan-m/ECC), commit
[`5af4395e5c52643b7f5ecc716079cd253504b354`](https://github.com/affaan-m/ECC/tree/5af4395e5c52643b7f5ecc716079cd253504b354).
Se consultó el commit mediante la API pública de GitHub y se descargaron los archivos por
ese SHA, sin clonar/instalar plugins ni ejecutar código del proveedor.

## Archivos conservados

Copias exactas en `server/skill-packs/ecc/*.source.txt`. `.gitattributes` evita transformar
sus saltos de línea. La extensión de texto y su ubicación no registran skills ni hooks.

| Archivo de origen | SHA-256 | Decisión |
|---|---|---|
| LICENSE | `326146379f01bb137c0a5d3c54770c1aa31076705c8b88a7f6b26a460f6221b2` | Conservar aviso completo |
| skills/verification-loop/SKILL.md | `5b06be54d4852f60e6cf1b04c6e9a4748554334eb3e41af6c0959b544e6464ae` | Adaptar criterios de revisión |
| skills/security-review/SKILL.md | `b9eb6416eebc8dda046674f0a2dbb3be88aff526d182b60a0f55998d3d6d0d8d` | Adaptar criterios de revisión |
| hooks/hooks.json | `9261a5b87959aae473c8145f44c4858965cbf6e6b9dc0d57cd914ef045eaf3a2` | Solo evidencia de revisión; no cargar |
| .codex/config.toml | `5f5cbe3f3fa0bd33f3a826a96996780975636c85f1209e8dafe7cee8419bad56` | Solo evidencia; no instalar configuración |

La [licencia fijada](https://github.com/affaan-m/ECC/blob/5af4395e5c52643b7f5ecc716079cd253504b354/LICENSE)
declara MIT y copyright 2026 Affaan Mustafa. Se conserva completa junto con los archivos y
el adaptador identifica la derivación. No se extiende esta declaración a otros proyectos,
dependencias o material no revisado. La ruta `.codex/README.md` respondió 404; no se infirió
su contenido ni se utilizó como evidencia.

## Adaptaciones

`ecc-verification-review` conserva las categorías de verificación como organización de
evidencia para `qa` y `reviewer`. No copia comandos de shell, un umbral fijo de cobertura,
chequeos periódicos, hooks ni búsquedas que impriman posibles secretos. Ausencia de un
comprobante se informa como no verificado. [Guía fijada](https://github.com/affaan-m/ECC/blob/5af4395e5c52643b7f5ecc716079cd253504b354/skills/verification-loop/SKILL.md).

`ecc-security-review` organiza hallazgos sobre acceso, validación, consultas, exposición de
datos y dependencias para `security` y `reviewer`. Adapta los criterios al contexto real;
no traslada automáticamente recetas de navegador a la app de escritorio. Excluye comandos
de instalación/actualización y no certifica ausencia de vulnerabilidades.
[Guía fijada](https://github.com/affaan-m/ECC/blob/5af4395e5c52643b7f5ecc716079cd253504b354/skills/security-review/SKILL.md).

Ambas son texto de referencia adaptado en `mad_api/ecc_adapter.py`, sin requisitos nuevos
de herramientas o permisos. Sus hashes cubren instrucciones adaptadas, compatibilidad,
origen, commit y hashes de fuente/licencia. El SHA de fuente y el SHA de adaptación son
distintos deliberadamente. Las guías no reemplazan el revisor independiente obligatorio.

El manifiesto de hooks contiene comandos Node que resuelven rutas y llaman scripts del
repositorio. No se revisaron exhaustivamente esos scripts: se excluye toda ejecución de
hooks, AgentShield y sus instaladores. El archivo de configuración Codex contiene referencias
a roles locales; no se verificó equivalencia con una versión instalada ni se importaron
sus opciones de concurrencia o permisos. Esos archivos son datos de revisión, no instrucciones
para este trabajo ni configuración de MAD/MADI.

## Activación controlada

La opción queda apagada. Para una activación posterior, el operador debe revisar la adaptación
y configurar en todos los procesos:

- `MAD_AGENT_FACTORY_ENABLED=true` y `MAD_TEAM_SKILLS_ENABLED=true`.
- IDs elegidos en `MAD_TEAM_ALLOWED_SKILLS`.
- `MAD_ECC_ENABLED=true` y `MAD_ECC_SKILLS_DIR` apuntando a la instantánea local.
- Referencias exactas `id@version:sha256` en `MAD_ECC_ALLOWED_SKILLS`.

Claves de esta revisión:

```text
ecc-verification-review@1:c18fe221603a3ad74b1e7a3dfba6e2d8df4b6c64e9f32a64e528dbd0eed6c4dd
ecc-security-review@1:c23ceab6a99f3324652f6b57b0c4c1cd037093190d99c24f8047e48129c920fe
```

Las claves se generan desde los manifiestos; si cambian, requieren nueva revisión del
operador. El directorio no se recorre: solo se leen nombres fijos revisados, con límite
de 128 KiB, comprobación de ruta y SHA-256. Archivos ausentes, cambiados o enlaces que salen
del directorio impiden disponibilidad. El texto descargado no se agrega a prompts ni se
evalúa: solo se usa la adaptación incluida en código. No se obtiene contenido de red al ejecutar.

`GET /v1/skills?includeEcc=true` permite revisar metadatos y `approvalKey` aun estando apagadas.
La consulta normal mantiene solo el catálogo interno para clientes anteriores. MADI solicita
el catálogo ampliado cuando MAD anuncia `contracts.eccSkills: 1`. Disponibilidad no es permiso
de ejecutar una acción, y retirar cualquiera de las autorizaciones bloquea los siguientes
controles de ejecución. No se interrumpen llamadas externas ya iniciadas.

## Validación pendiente

Pruebas y demos se dejan al final por instrucción del usuario: integridad tras checkout,
snapshot alterado/ausente, rutas enlazadas, cambios de allowlist y flags, reinicios, permisos,
compatibilidad de contratos, API con/sin ECC y presentación de procedencia en MADI.
Faltan también adaptación de workflow verificable/aprendizaje y evaluación independiente
de AgentShield; no se declara ECC integrado de forma completa.
