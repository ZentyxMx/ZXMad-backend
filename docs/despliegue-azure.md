# MAD en una VM de Azure (modo nube + código en NVIDIA)

Para probar MAD completo sin servidor GPU: todos los modelos corren en la API de NVIDIA (a través de
LiteLLM) y el agente `code` usa el modelo de código en la nube (`-NvidiaCode`, excepción a la regla 3
del 2026-10-14). La VM solo corre contenedores: PostgreSQL, Qdrant, NATS, LiteLLM, `mad-api`,
`mad-runner` y Caddy (HTTPS).

## Qué hay creado (prueba del 2026-10-14)

| Recurso | Valor |
|---|---|
| Suscripción | S4B - Automation Hub |
| Grupo de recursos | `rg-s4b-mad-test` (centralus), etiquetas `app=mad purpose=test` |
| VM | `mad-test-vm`, Standard_D2s_v4 (2 vCPU, 8 GB + 4 GB de swap), Ubuntu 24.04, disco 64 GB |
| Nombre | `s4b-mad-test.centralus.cloudapp.azure.com` |
| Firewall (NSG) | 22 solo desde la IP del operador; 80 y 443 abiertos (80 solo para el certificado) |
| Código | `/opt/mad` (copia del repo, sin `.env` ni secretos de este PC) |
| `.env` | generado en la VM (contraseñas de infraestructura y `MAD_DOMAIN`), permisos 600 |

D2s_v5 no estaba disponible para la suscripción en mexicocentral ni en centralus; D2s_v4 es el mismo
tamaño.

## Arrancar (una vez, con la key de NVIDIA)

```bash
ssh madadmin@s4b-mad-test.centralus.cloudapp.azure.com
cd /opt/mad
pwsh ./mad.ps1 up -NvidiaCode -Vm        # pide la key nvapi- (no se guarda en disco)
pwsh ./mad.ps1 employee "Tu nombre" -Admin   # imprime el token una vez: guárdalo
```

La key vive solo en el entorno del proceso que levanta los contenedores (LiteLLM y la API de
medios). Si la VM se reinicia, los contenedores vuelven solos con la key que tenían; si se recrean
(`up` otra vez), `mad.ps1` la vuelve a pedir.

En MADI: pestaña MAD › Conexión, dirección `https://s4b-mad-test.centralus.cloudapp.azure.com` y el
token del empleado.

## El agente de código en NVIDIA

- No hay modelo propio de código (`MAD_CODE_ENABLED=false`); el agente trabaja con el alias
  `mad-code-cloud` de `litellm/cloud.yaml` (hoy `nvidia/nemotron-3-ultra-550b-a55b`, con llamadas a
  herramientas). Para usar otro modelo del catálogo de NVIDIA, cambia esa línea y vuelve a hacer `up`.
- Solo trabaja en los repos con `"cloudCode": true` en `code/repos.nvidia.json` (otro archivo con
  `MAD_REPOS_FILE`) y en los proyectos nuevos de MADI (MAD › Nuevo proyecto) mientras
  `MAD_CODE_CLOUD_PROJECTS=true` (por defecto en este modo).
- Cada tarea pide la aprobación **crítica** `cloudCode` ("el código sale de tu organización hacia
  NVIDIA"). Denegarla o dejarla caducar falla la tarea sin enviar nada. Después siguen el Safety Guard
  sobre el diff, `apply` y `push` (crítico) como siempre.
- `mad-runner` corre las pruebas sin red con Node 22 y las dependencias de las plantillas
  (`Dockerfile.runner-projects`).

## Operación

```bash
pwsh ./mad.ps1 status -NvidiaCode -Vm     # contenedores
pwsh ./mad.ps1 logs -NvidiaCode -Vm       # últimas líneas de mad-api
pwsh ./mad.ps1 down -NvidiaCode -Vm       # apagar (los datos quedan en los volúmenes)
```

Para no pagar cuando no se usa: `az vm deallocate -g rg-s4b-mad-test -n mad-test-vm` (y `az vm start`
para volver; la IP y el nombre se conservan). Para borrar todo: `az group delete -n rg-s4b-mad-test`.

Si cambia la IP del operador, actualiza la regla `allow-ssh-admin` del NSG `mad-test-vmNSG`.
