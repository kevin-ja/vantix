# mlflow_server

Servidor de tracking de MLflow propio en AWS: **desechable, con el estado en S3** (Litestream) y HTTPS vía CloudFront.
Arquitectura, alcance y limitaciones: [`docs/architecture.md`](docs/architecture.md).

En los nombres de los recursos, `<NAME>` es el prefijo con que se levanta (en Vantix, `vantix-mlflow`).

## 1. Componentes

| Componente | Qué es |
|---|---|
| **Servidor de MLflow** | MLflow 3.18 con usuario y contraseña, en un servidor propio y desechable |
| **Acceso** | La URL pública por HTTPS; solo por ella se llega al servidor |
| **Base de datos** | Experimentos, runs, registro de modelos y usuarios (SQLite), replicada a S3 (`registry/`) |
| **Almacén de artefactos** | Los archivos de cada run: modelos, perfiles, tablas (`artifacts/`) |
| **Imagen del servidor** | La imagen Docker de MLflow, etiquetada con su commit |

### 1.1. Recursos de AWS asignados a cada componente

| Componente | Recursos de AWS |
|---|---|
| **Servidor de MLflow** | 1. EC2 `t3.small` con Docker Compose (disco EBS de 16 GB, desechable), acceso por SSM (sin SSH)<br>2. IAM: rol de la EC2<br>3. VPC y subred por defecto + security group (solo acepta a CloudFront)<br>4. SSM Parameter Store `/<NAME>/admin-password` y `/<NAME>/flask-secret-key` |
| **Acceso** | 1. CloudFront (HTTPS, sin caché)<br>2. Elastic IP (origen fijo de CloudFront) |
| **Base de datos** | 1. SQLite en el disco de la EC2<br>2. S3 `<NAME>-<cuenta>/registry/` (réplica continua, 7 días de historial) |
| **Almacén de artefactos** | 1. S3 `<NAME>-<cuenta>/artifacts/` (cifrado, sin acceso público, **sin versionado**) |
| **Imagen del servidor** | 1. ECR `<NAME>` (tags inmutables; conserva las 10 más recientes) |

## 2. Función de cada componente

| Componente | Función |
|---|---|
| **Servidor de MLflow** | Recibe el registro de cada entrenamiento y las promociones, y muestra la interfaz web. Se puede apagar, destruir o reemplazar sin perder nada: todo su estado está en S3. |
| **Acceso** | Da HTTPS sin dominio propio y una URL que no cambia aunque la EC2 se reemplace. El servidor no se expone directamente. |
| **Base de datos** | Lleva el registro de experimentos, métricas, versiones de modelos (`@champion`) y usuarios. Cada cambio se copia a S3 en ~1 s, así se recupera si la EC2 se pierde. |
| **Almacén de artefactos** | Conserva todos los modelos y archivos de cada run. Los clientes suben y bajan a través del servidor, sin credenciales de S3. |
| **Imagen del servidor** | Fija exactamente qué versión de MLflow corre. Cambiarla reemplaza la EC2. |

## 4. Ciclo de vida del servidor

### 4.1. Cómo está construido

Hay **dos niveles**:

**1. Infraestructura (Terraform, `infra/`):** crea el bucket, la imagen en ECR, la EC2, la IP, CloudFront, los permisos y
las contraseñas. Si cambia la imagen o la configuración, **reemplaza** la EC2.

**2. Contenedores (Docker Compose, `compose.yml`):** corren dentro de la EC2, en este orden:

| Contenedor | Qué hace | Cuándo |
|---|---|---|
| `restore-registry`, `restore-auth` | Restauran las bases desde S3 si el disco está vacío | Al arrancar (corren y terminan) |
| `mlflow` | El servidor | Siempre encendido |
| `replicate` | Copia cada cambio de las bases a S3 | Siempre encendido |

**Puntos clave**

- **El estado no vive en la EC2:** las bases se replican a S3 y los artefactos se escriben directo en S3.
- **Un solo escritor a la vez** (SQLite): alcanza para un entrenamiento a la vez más alguna promoción.

### 4.2. Arranque

1. **Preparación:** la EC2 lee la contraseña y la clave de SSM y descarga la imagen de ECR.
2. **Restauración:** si el disco está vacío (EC2 nueva), trae las bases desde S3.
3. **Servidor:** levanta MLflow y espera a que responda (`/health`).
4. **Réplica:** empieza a copiar cada cambio a S3.

Tarda ~30 s si la EC2 estaba apagada y 2-3 min si es nueva.

## 5. MLOps – Servidor de MLflow

### 5.1. Operación

- **Encendido y apagado:** los workflows de entrenamiento, promoción y rollback lo encienden si está apagado, y al
  terminar lo apagan solo si lo encendieron ellos (entrenamiento lo deja encendido con `keep_mlflow_on`). A mano:
  `make start` / `make stop`.
- **Actualizar:** se hace commit y luego `make up`. Construye la imagen nueva y reemplaza la EC2, que restaura el estado
  desde S3.
- **Bajar el cómputo:** `make down` destruye la EC2, la IP y CloudFront. Conserva el bucket, la imagen y la contraseña.

### 5.2. Versionamiento y reproducibilidad

- **Imagen:** etiqueta inmutable = commit de `docker/`. `make up` exige que `mlflow_server/` esté commiteado.
- **Python:** dependencias con *hash*.
- **Contenedores de apoyo:** por *digest* (huella de la imagen).
- **Terraform:** versión exacta y providers con *hash*.
- **Sistema operativo:** AMI fija.

### 5.3. Respaldo y recuperación

- **Bases:** réplica continua a S3 cada ~1 s, con 7 días de historial para volver a un punto anterior.
- **Pérdida máxima:** ~1 s de escrituras si la EC2 muere de golpe.
- **Prueba:** `make recreate-test` destruye la EC2 y comprueba que todo vuelve desde S3.

### 5.4. CI/CD

- **Validaciones automáticas:** en cada PR y en cada cambio a `main`, GitHub valida su Terraform.
- **Pruebas:** `make smoke` comprueba el login, un run, un artefacto y el registro de modelos. Se corren a mano contra el
  servidor.
- **Construcción y despliegue:** no hay workflow: se hace con `make up`.

### 5.5. Gestión de artefactos y modelos

- **Qué guarda:** los artefactos de todos los runs en `artifacts/`, y el registro de modelos (versiones y `@champion`)
  en la base.
- **Sin versionado en el bucket:** Litestream ya guarda el historial de las bases. Un artefacto borrado no se recupera.
- **Imágenes:** ECR conserva las 10 más recientes.

## Estructura

```
docker/        Dockerfile + requirements.in/.txt (lock con hashes) + basic_auth.ini
compose.yml    restore (Litestream) → mlflow → replicate (Litestream)
litestream.yml réplica continua de las bases SQLite a S3
infra/         Terraform: S3, ECR, EC2, Elastic IP, CloudFront, IAM, SSM (+ user_data de la EC2)
tests/         test de humo y de persistencia
Makefile       todos los comandos
```

## Requisitos

AWS CLI con un perfil, Terraform 1.15.8, Docker con `buildx`, `uv`, `session-manager-plugin` y un bucket para el
estado de Terraform.

## Uso

```bash
make venv                                  # una vez: Python 3.11.18 + deps de los tests (con hashes)
make up STATE_BUCKET=<bucket-estado>       # crea todo; con cambios commiteados, actualiza (reemplaza la EC2)
make status | url | password               # estado, URL y contraseña de admin
make smoke                                 # test de humo
make recreate-test                         # resiliencia: destruye la EC2 y verifica que el estado vuelve de S3
make stop | start                          # apagar / encender (el estado vive en S3)
make down                                  # quita el cómputo; conserva bucket, imagen y contraseña
```

Autocontenido: no depende del repo que lo aloja. Variables: `STATE_BUCKET` (obligatoria), `AWS_PROFILE`, `REGION`, `NAME`
(prefijo de los recursos, por defecto `mlflow-server`).

Clientes:

```bash
export MLFLOW_TRACKING_URI=$(make -s url) MLFLOW_TRACKING_USERNAME=admin MLFLOW_TRACKING_PASSWORD=$(make -s password)
```
