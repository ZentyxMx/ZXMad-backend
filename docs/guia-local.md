# Guía: MAD en local (en tu PC)

Hay dos formas de correr MAD en tu PC:

- **A. Con Docker (`.\mad.ps1`)**: el stack completo, con PostgreSQL, Qdrant, NATS y LiteLLM. Es la recomendada.
- **B. Sin Docker (`server\local.ps1`)**: un solo proceso con SQLite y Qdrant embebido. Sirve para probar rápido.

---

## A. Con Docker (`mad.ps1`, en la raíz del repo)

### Requisitos

- Docker Desktop abierto.
- Tu key de NVIDIA (`nvapi-...`). El script te la pide sin mostrarla y no la guarda en disco. Para que no te la
  pida cada vez, ponla en la sesión con `$env:NVIDIA_API_KEY = "nvapi-..."`.
- La primera vez que corres `up` se crea `.env` con contraseñas locales (Postgres, Qdrant, LiteLLM, NATS,
  runner…). No lo edites salvo para lo que se explica abajo.

### Variantes de `up`

| Comando | Qué levanta | Cuándo usarlo |
|---|---|---|
| `.\mad.ps1 up` | Modo nube: todos los modelos de NVIDIA vía LiteLLM. El agente `code` está apagado | El uso normal en tu PC |
| `.\mad.ps1 up -PcCode` | Nube + agente de código en tu GPU (Ollama `qwen3:8b`, ~5.2 GB la primera vez) y el repo MADI montado | Quieres que MAD edite código con un modelo propio |
| `.\mad.ps1 up -NvidiaCode` | Nube + agente de código en el modelo de nube de NVIDIA (`mad-code-cloud`). Solo en repos con `"cloudCode": true` (`code/repos.nvidia.json`) y en proyectos nuevos. Cada tarea pide aprobación | No tienes GPU (por ejemplo, la VM) |
| `.\mad.ps1 up -Workers 2` | Además, 2 `mad-worker` que se reparten los objetivos | Probar la carga repartida |
| `.\mad.ps1 up -Observability` | Además, Prometheus (http://127.0.0.1:9090) y Jaeger (http://127.0.0.1:16686), con trazas activadas | Ver métricas y trazas |
| `.\mad.ps1 up -Ollama` | Además, el perfil de Ollama | Normalmente junto con `-Gpu` |
| `.\mad.ps1 up -Gpu` | Pool vLLM local, sin NVIDIA. Necesita los repos de modelos en `.env` (`MAD_PLAN_REPO`, `MAD_CODE_REPO`…) | Solo en un servidor GPU grande, no en un PC normal |
| `.\mad.ps1 up -Gpu -Claude` | Además, `mad-claude`: delegar código en Claude Code. Pide la key `sk-ant-...`. Solo en repos con `"claudeCode": true` | Servidor GPU con delegación |

Las opciones se pueden combinar. Por ejemplo: `.\mad.ps1 up -PcCode -Workers 2 -Observability`.

Hay combinaciones que no se permiten:

- `-NvidiaCode` no va con `-Gpu` ni con `-PcCode` (el script falla).
- `-Vm` es solo para la VM de Azure y necesita `MAD_DOMAIN` en `.env` (ver `docs/despliegue-azure.md`).

Cuando termina, verás algo como `MAD is up: http://127.0.0.1:8080 (...)`.

### Operar

```powershell
.\mad.ps1 status      # contenedores
.\mad.ps1 logs        # últimas 200 líneas de mad-api
.\mad.ps1 down        # apagar
```

> ⚠️ Pasa a `status` y `down` las **mismas opciones** que usaste en `up` (por ejemplo
> `.\mad.ps1 down -PcCode -Observability`). Si no, Compose no ve los servicios de esos perfiles y se quedan
> corriendo. La única excepción son los workers: `down` los incluye siempre.

### Variables de `.env` que sí puedes tocar

| Variable | Para qué | Valor por defecto |
|---|---|---|
| `MAD_API_PORT` | Puerto de la API | `8080` |
| `MAD_API_BIND` | En qué interfaz escucha. `127.0.0.1` = solo tu PC; `0.0.0.0` = tu red (cuidado) | `127.0.0.1` |
| `MADI_REPO_PATH` | Ruta del repo MADI con `-PcCode` | `../madi` |
| `MAD_PROJECTS_PATH` | Dónde van los "Nuevo proyecto" de MADI | `../proyectos` con `-PcCode`, `./proyectos` con `-NvidiaCode` |
| `MAD_PC_CODE_CONTEXT` | Contexto de Ollama con `-PcCode` | `16384` |
| `MAD_CODE_CLOUD_PROJECTS` | Permitir el modelo de nube en proyectos nuevos con `-NvidiaCode` | `true` |

Después de cambiar algo, vuelve a correr `.\mad.ps1 up …` con tus opciones.

### Crear usuarios (con MAD arriba)

```powershell
# Empleado normal en el departamento "General" (si el departamento no existe, se crea)
.\mad.ps1 employee "Ana Pérez"

# En otro departamento, y como administrador
.\mad.ps1 employee "Martí David" -Department "Desarrollo" -Admin

# Solo crear un departamento
.\mad.ps1 department "Ventas"
```

Te imprime el `employee: e-...` y el **token, que se muestra una sola vez** (MAD solo guarda su hash). Pégalo
en **MADI → MAD**, con la dirección `http://127.0.0.1:8080`. El token caduca a los 90 días.

Cada departamento tiene su propia base de conocimiento: los empleados de un departamento no ven los documentos
de otro.

### Administrar usuarios

```powershell
.\mad.ps1 admin list-departments
.\mad.ps1 admin list-employees [<departamento-id>]
.\mad.ps1 admin rotate-token <empleado-id>      # token nuevo; el anterior deja de servir
.\mad.ps1 admin revoke <empleado-id>            # bloquea su token
.\mad.ps1 admin activate <empleado-id>          # lo reactiva
.\mad.ps1 admin set-role <empleado-id> admin    # o member
.\mad.ps1 admin verify-audit <goal-id>          # o kb-<departamento-id>
.\mad.ps1 admin create-mcp-token <empleado-id> "Claude Code" --scopes mad:read mad:execute --days 30
```

El último comando crea un token `mcp_` para conectar Claude Code u otro cliente MCP a `/mcp`.

---

## B. Sin Docker (`server\local.ps1`)

Requisito: `uv` instalado y haber corrido `uv sync` en `server` una vez.

```powershell
cd server
.\local.ps1                 # API en http://127.0.0.1:8080 (te pide la key nvapi-)
.\local.ps1 -Port 9000      # en otro puerto
```

- Los datos (`mad.db`, Qdrant, artefactos) quedan en `%LOCALAPPDATA%\MAD\server`.
- Ya vienen activados la visión, la imagen y el video de NVIDIA, y lee `mcp\servers.json`.
- El agente `code` está **apagado**. Aquí no existen `-PcCode`, `-Workers` ni las demás opciones.
- Si pones la key en `$env:MAD_VLLM_API_KEY`, no te la pregunta.

Crear usuarios aquí es en dos pasos, porque no hay atajo `employee`. Se puede hacer con el servidor apagado.

```powershell
.\local.ps1 admin create-department "General"
#  -> department: d-xxxxxxxxxx
.\local.ps1 admin create-employee d-xxxxxxxxxx "Ana Pérez" --email ana@empresa.com --admin
#  -> employee: ...   token (shown once ...): ...
```

Los demás comandos (`list-employees`, `rotate-token`, `revoke`, `set-role`, `create-mcp-token`…) son iguales:
cambia `.\mad.ps1 admin` por `.\local.ps1 admin`.

> Las dos formas tienen bases de datos distintas. Un usuario creado en Docker no existe en `local.ps1`, y al
> revés.

---

## Arranque rápido típico

```powershell
$env:NVIDIA_API_KEY = "nvapi-..."
.\mad.ps1 up -PcCode
.\mad.ps1 employee "Tu nombre" -Admin     # copia el token y pégalo en MADI → MAD
```
