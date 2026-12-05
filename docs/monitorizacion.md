# Sistema de Monitorización

Compara cada lote nuevo con los datos con los que se entrenó el `@champion` (el **benchmark**): calidad de los datos
(*Data Quality*) y cambios de comportamiento (*Data Drift*). Guarda las métricas en PostgreSQL y las muestra en Grafana,
con alertas. **No cambia el modelo ni los scores.**

Diseño: [`doc/monitorization_arch.md`](../monitorization/doc/monitorization_arch.md) · CI/CD: [`doc/ci_cd.md`](../monitorization/doc/ci_cd.md)


## 1. Componentes

| Componente | Qué es |
|---|---|
| **Fuente de datos** | Las apuestas, por lote (`raw/`), y la ficha del modelo en uso (`models/champion/`); solo se leen |
| **Motor de monitoreo** | Un servidor propio que corre los jobs del backend (`build_benchmark` y `run_monitoring`) |
| **Benchmark** | La referencia del `@champion`: las métricas y features de los datos con los que se entrenó (`benchmark/`) |
| **Base de métricas** | PostgreSQL: las métricas de cada corrida, con sus respaldos (`backups/`) |
| **Dashboard y alertas** | Grafana: muestra las métricas y avisa por correo |

### 1.1. Recursos de AWS asignados a cada componente

| Componente | Recursos de AWS |
|---|---|
| **Fuente de datos** | 1. S3 `vantix-<cuenta>-data/raw/` y `models/champion/` (solo lectura) |
| **Motor de monitoreo** | 1. EC2 `t3.small` con Docker Compose, acceso por SSM (sin SSH)<br>2. ECR `vantix-monitoring-backend` (imagen del backend; tags inmutables = commit)<br>3. SSM Parameter Store `/vantix-monitoring/backend-image` (qué imagen está vigente)<br>4. IAM: rol de la EC2<br>5. VPC y subred por defecto + security group (solo acepta a CloudFront) |
| **Benchmark** | 1. S3 `vantix-monitoring-<cuenta>/benchmark/` (versionado, cifrado, sin acceso público) |
| **Base de métricas** | 1. PostgreSQL 17 (contenedor en la EC2)<br>2. Disco EBS de 10 GB aparte, que sobrevive al reemplazo de la EC2<br>3. S3 `vantix-monitoring-<cuenta>/backups/` (las versiones viejas se borran a los 90 días) |
| **Dashboard y alertas** | 1. Grafana 11.2 (contenedor en la EC2)<br>2. Elastic IP + CloudFront (HTTPS)<br>3. SES (envío de correos) + IAM: usuario SMTP (solo puede enviar)<br>4. SSM Parameter Store (contraseñas de Postgres, Grafana y SMTP) |

## 2. Función de cada componente

| Componente | Función |
|---|---|
| **Fuente de datos** | Entrega el lote que se revisa y la versión del `@champion`, que dice contra qué benchmark comparar. El monitoreo no la modifica. |
| **Motor de monitoreo** | Corre los jobs bajo demanda, con la imagen que aprobó el CI.<br>1. **`build_benchmark`**: calcula la referencia del `@champion` con sus datos de entrenamiento.<br>2. **`run_monitoring`**: mide la calidad del lote nuevo y su drift contra el benchmark. |
| **Benchmark** | Conserva la referencia de cada `@champion`, con los cortes fijos del PSI. Así todas las corridas se comparan contra lo mismo. |
| **Base de métricas** | Guarda cada corrida y sus métricas, con el nivel y la alerta ya calculados. Se respalda al final de cada corrida y se restaura sola si el disco se pierde. |
| **Dashboard y alertas** | Muestra la evolución de las métricas y envía un correo si la última corrida tiene alertas. **Solo avisa**: no frena la inferencia ni cambia el modelo. |

## 4. Pipeline de Monitorización

### 4.1. Cómo está construido el pipeline

No corre en SageMaker. Son **dos jobs** del backend (Python, en Docker) que corren en la EC2 del monitoreo. GitHub los
lanza por SSM con `server/monitoring.sh`, que descarga la imagen vigente y ejecuta el job.

**Qué es código y qué es artefacto**

| Pieza | Tipo | Dónde vive |
|---|---|---|
| Jobs, métricas y umbrales | Código (imagen del backend) | `src/monitoring/` (umbrales en `settings.py`) |
| Limpieza y features RFM | Código (el mismo del entrenamiento) | `pipelines/common/features.py` |
| Referencia del `@champion` | Artefactos `benchmark.json` y `reference_features.parquet` | `benchmark/model_version=<v>/` |
| Respaldo de la base | Artefacto `monitoring.dump` | `backups/` |
| Dashboard y reglas de alerta | Código (como configuración) | `grafana/` |

**Puntos clave**

- **No usa el modelo** (sin scikit-learn): del `@champion` solo lee su versión.
- El drift se mide sobre las 5 features RFM **antes** del preprocesamiento, y solo con las filas que el entrenamiento
  aceptaría.
- El benchmark está atado a la versión del `@champion`. Si se promueve otro, hay que volver a construirlo.

### 4.2. build_benchmark (job del backend, en la EC2)

1. **Modelo en uso:** lee la versión y la fecha de corte del `@champion`.
2. **Ingesta:** carga el lote con el que se entrenó (`ingest_date` obligatorio).
3. **Data Quality:** calcula las 5 métricas de calidad de referencia.
4. **Features RFM:** las calcula con el mismo código del entrenamiento.
5. **Bins del PSI:** fija los cortes de cada feature (deciles) para que todas las corridas sean comparables.
6. **Guardado:** sube `reference_features.parquet` y, al final, `benchmark.json` a `benchmark/model_version=<v>/`, y
   registra la corrida en Postgres.

### 4.3. run_monitoring (job del backend, en la EC2)

1. **Benchmark:** busca el del `@champion` vigente. Si no existe, se detiene y pide correr `build_benchmark`.
2. **Fechas:** con `auto`, usa el último lote de `raw/` y el día anterior como fecha de corte. El lote debe ser
   posterior al del benchmark.
3. **Data Quality:** mide nulos, duplicados, valores inválidos, consistencia y completitud (que no falten días en la
   ventana).
4. **Features RFM:** descarta las filas que el entrenamiento rechazaría y calcula las 5 features.
5. **Data Drift:** compara cada feature con el benchmark con PSI (cuánto cambió la distribución) y KS (si el cambio
   es estadísticamente real).
6. **Registro:** guarda la corrida, sus métricas y sus alertas en Postgres.
7. **Respaldo:** sube una copia de la base a `backups/`.
8. **Alerta:** Grafana revisa la última corrida y, si tiene alertas, envía el correo.

## 5. MLOps – Sistema de monitorización

### 5.1. Orquestación y ejecución

- **Cómo se inicia:** desde GitHub Actions, con el workflow `run_monitoring_manual`. Enciende la EC2 si está apagada,
  corre el job y, si se pide (`stop_after`), la apaga al terminar.
- **Manual o automática:** siempre manual. La lanza el especialista cuando llega un lote. `build_benchmark` se corre una
  vez por cada `@champion`.
- **Sin aprobación:** solo lee datos y escribe métricas; no toca el modelo ni los scores. Solo puede lanzarse desde
  `main`, y una corrida a la vez.

### 5.2. Versionamiento y reproducibilidad

- **Código:** cada imagen del backend se etiqueta con su *commit* y cada corrida lo anota en Postgres.
- **Imagen vigente:** la indica el puntero de SSM, que guarda su historial.
- **Referencia:** un benchmark por versión del `@champion`, con cortes del PSI fijos.
- **Entorno fijado:** dependencias con *hash*, imágenes de Postgres y Grafana por *digest* (huella de la imagen) y AMI fija.

### 5.3. Registro de métricas y alertas

- **Registro:** todo queda en Postgres, en las tablas `runs` (cada corrida), `data_quality` y `data_drift`.
- **Umbrales:** viven en un solo lugar (`settings.py`), y el backend marca la alerta. Hay alerta desde **cambio
  moderado**: PSI ≥ 0,1 o KS ≥ 0,05 en cualquier feature, duplicados ≥ 0,5 %, y cualquier nulo, valor inválido,
  inconsistencia o día faltante.
- **Aviso:** dos reglas de Grafana (Data Quality y Data Drift). El correo se repite como máximo cada 7 días.
- **Qué hacer con una alerta:** lo decide una persona (calidad → ajustar el preprocesamiento; drift → evaluar reentrenar).
  Ver la [guía de evaluación](../monitorization/doc/monitorization_arch.md#6-guía-de-evaluación-para-el-especialista-next-steps).

### 5.4. CI/CD

- **Validaciones automáticas:** en cada PR, `ci_monitoring` corre las pruebas del backend y valida su Terraform. Es un
  check obligatorio: sin él en verde no se puede unir a `main`.
- **Pruebas:** cubren las métricas de calidad y de drift.
- **Construcción y publicación:** al mergear cambios en el código de la imagen (incluido lo compartido de
  `pipelines/common/`), el CI construye la imagen, la sube a ECR y actualiza el puntero. Si las pruebas fallan, el
  puntero sigue en la última versión buena.
- **Rollback:** `cd monitorization && make set-image TAG=<tag anterior>`.
- **Infraestructura:** Terraform no despliega código. Un cambio de infra reemplaza la EC2; los datos vuelven del disco
  EBS o del respaldo.

### 5.5. Gestión de artefactos

- **Benchmark:** `benchmark/model_version=<v>/` guarda `benchmark.json` (metadatos, métricas de calidad y cortes del PSI)
  y `reference_features.parquet` (las features de referencia, necesarias para el KS).
- **Respaldos:** `backups/monitoring.dump`, uno por corrida. El bucket es versionado y borra las versiones viejas a los
  90 días.
- **Imágenes:** ECR conserva las 10 más recientes.

# Setup del sistema

La guía va del Paso 0 al 7, en orden. Los pasos 1 al 4 preparan todo y se hacen **una sola vez**, con los scripts de
[`setup/`](../monitorization/setup/). El 5 se repite con cada champion nuevo y el 7 con cada lote.

| Paso | Qué se logra | Cómo | Dónde actúa |
|---|---|---|---|
| [0](#paso-0--completar-el-setup-de-entrenamiento) | Todo lo compartido y un `@champion` | guía de entrenamiento | — |
| [1](#paso-1--comprobar-los-requisitos) | Saber que no falta nada | `paso1.sh` | solo lee |
| [2](#paso-2--configurar-el-correo-de-alertas) | Correo de alertas y bucket de datos | `paso2.sh` | tu máquina |
| [3](#paso-3--levantar-el-monitoreo) | Servidor, base de datos y Grafana | `paso3.sh` | AWS 💰 |
| [4](#paso-4--conectar-github-con-el-monitoreo) | GitHub sabe a qué AWS conectarse | `paso4.sh` | GitHub |
| [5](#paso-5--construir-el-benchmark) | Referencia del champion | GitHub Actions | AWS 💰 |
| [6](#paso-6--crear-un-lote-de-prueba-opcional) | Un lote para probar, si no tienes datos nuevos | `paso6.sh` | AWS |
| [7](#paso-7--correr-el-monitoreo) | Métricas y alertas de un lote | GitHub Actions | AWS 💰 |

💰 = cobra mientras la EC2 está encendida.

## Camino rápido: los pasos 1 al 4 con un comando

Después del [Paso 0](#paso-0--completar-el-setup-de-entrenamiento), con el mismo `.env` (`ALERT_EMAIL` es obligatorio):

```bash
make monitoring-up
```

Informa, pide una confirmación y corre los pasos en orden. Termina con la EC2 encendida y Grafana respondiendo. Si falta
el `@champion` o algo del entrenamiento, se detiene y dice qué correr. Repetirlo continúa donde quedó.

| Comando | Qué hace |
|---|---|
| `make monitoring-check` | solo lee: qué está listo y qué falta |
| `make monitoring-down` | 💰 apaga la EC2; no borra nada |
| `make monitoring-sample-batch TIPO=estable` | [Paso 6](#paso-6--crear-un-lote-de-prueba-opcional); también `TIPO=degradado` y `LOTE=AAAA-MM-DD` |

Sigue en el [Paso 5](#paso-5--construir-el-benchmark). Lo de abajo explica cada paso; sus `paso*.sh` hacen lo mismo uno por
uno y se conservan como respaldo. Única diferencia: `paso3.sh` no enciende una EC2 apagada.

## Paso a paso

**Cómo se comportan los scripts:** igual que los de entrenamiento. Revisan, muestran qué falta, preguntan `[y/n]` y
comprueban el resultado. Sin una `y` no cambian nada, repetirlos es seguro y no piden credenciales.

Los comandos se corren **desde la raíz del repo**. En los ejemplos tu repo es `ana/vantix`. Si tu perfil de AWS no se
llama `vantix`, agrega `--profile=NOMBRE`.

### Paso 0 · Completar el setup de entrenamiento

**Por qué:** el monitoreo compara contra los datos del champion y reutiliza las herramientas, sesiones e infraestructura.

Completa los pasos 0 al 13 de [`pipelines/training/README.md`](entrenamiento.md).

### Paso 1 · Comprobar los requisitos

**Por qué:** el monitoreo da por hecho cosas de tu cuenta que es mejor comprobar antes de crear nada.

```bash
bash monitorization/setup/paso1.sh
```

**Qué hace:** solo lee. Comprueba GitHub, AWS, el champion y los datos, y lo que está **fijo** en el código: la VPC por
defecto, su subred en `us-east-1a` y la imagen base del servidor (AMI). Si algo falta, dice cómo resolverlo.

### Paso 2 · Configurar el correo de alertas

**Por qué:** Grafana avisa por correo cuando hay alertas. No es una credencial, pero es un dato personal: se guarda en
`monitorization/infra/terraform.tfvars`, que no se sube a git.

```bash
bash monitorization/setup/paso2.sh --alert-email=ana@ejemplo.com
```

**Qué hace:** guarda el correo y el bucket de datos, que lee de la infraestructura. Conserva lo demás del archivo.

### Paso 3 · Levantar el monitoreo

**Por qué:** crea dónde se calculan, guardan y ven las métricas. Corre en su propio servidor para no depender de
SageMaker ni afectar a los otros sistemas.

```bash
bash monitorization/setup/paso3.sh
```

**Qué hace:** la primera vez construye la imagen del backend, la sube a ECR y crea la infraestructura. Después solo
actualiza la infraestructura: la imagen la publica el CI. Exige que `monitorization/` esté **commiteado**, porque la
imagen se etiqueta con su commit.

| Recurso | Para qué |
|---|---|
| EC2 + disco EBS de datos | PostgreSQL, Grafana y el job. El disco sobrevive si la EC2 se reemplaza |
| CloudFront | Grafana por HTTPS; el servidor no se expone directamente |
| Bucket `vantix-monitoring-<cuenta>` | benchmark y respaldos de la base |
| ECR y puntero en SSM | imágenes del backend y cuál está vigente |
| SES | envío de los correos de alerta |
| Roles `vantix-monitoring-github-ci` y `-run` | uno publica la imagen; el otro solo enciende la EC2 y ejecuta el job |

- **Confirma el correo:** AWS te envía un mensaje de verificación que vence a las 24 horas. Sin confirmarlo todo funciona,
  pero no llegan correos. Si venció, el script muestra cómo pedir otro.
- **Un cambio puede reemplazar la EC2:** el script lo avisa antes. Si el plan borrara los datos, se detiene.
- 💰 La EC2 queda **encendida**: apágala con `cd monitorization && make stop`.

### Paso 4 · Conectar GitHub con el monitoreo

**Por qué:** los workflows necesitan saber qué roles usar y dónde está Grafana: 3 variables, que no son secretos. Van a
nivel de repo y no en `production`, porque estos workflows **no piden aprobación**: no tocan el modelo ni los scores.

```bash
bash monitorization/setup/paso4.sh
```

**Qué hace:** lee los valores de la infraestructura, los guarda en GitHub y comprueba que AWS confía en la rama `main` de
tu repo.

### Paso 5 · Construir el benchmark

**Por qué:** es la referencia contra la que se compara todo. Debe hacerse con los **mismos datos** que entrenaron al
champion, y repetirse cada vez que se promueve otro.

**Actions** → **run_monitoring_manual** → **Run workflow** (rama `main`):

| Campo | Qué poner con el dataset de la guía |
|---|---|
| `job` | `build_benchmark` |
| `ingest_date` | `2025-04-30` (el lote con el que se entrenó) |
| `snapshot_date` | `auto` (aquí no se usa) |
| `stop_after` | sin marcar |

El workflow enciende la EC2 solo. Desde la terminal:

```bash
gh workflow run run_monitoring_manual.yml -R ana/vantix --ref main -f job=build_benchmark -f ingest_date=2025-04-30
```

### Paso 6 · Crear un lote de prueba (opcional)

**Por qué:** el monitoreo necesita un lote distinto del benchmark. Si aún no tienes datos nuevos, puedes generar uno.

```bash
bash monitorization/setup/paso6.sh --tipo=estable       # lote 2025-06-30
bash monitorization/setup/paso6.sh --tipo=degradado     # lote 2025-07-31
```

| Tipo | Qué tiene | Resultado esperado |
|---|---|---|
| `estable` | el mismo comportamiento, en otras fechas | 0 alertas |
| `degradado` | nulos, duplicados, días sin datos, montos y cuotas alterados | 10 alertas |

🚨 **Queda junto a los datos reales y no se puede sobrescribir.** Si es el más reciente, pasa a ser "el último": la
inferencia y el monitoreo lo usarían con fechas `auto`. Por eso esta guía usa siempre fechas explícitas.

### Paso 7 · Correr el monitoreo

**Por qué a mano:** lo lanza el especialista cuando llega un lote, y él decide qué hacer con el resultado. Reentrenar
nunca es automático.

**Actions** → **run_monitoring_manual** → **Run workflow** (rama `main`):

| Campo | Qué es | Ejemplo (lote estable) |
|---|---|---|
| `job` | qué se ejecuta | `run_monitoring` |
| `ingest_date` | lote que se revisa | `2025-06-30` |
| `snapshot_date` | día de corte: el anterior al lote | `2025-06-29` |
| `stop_after` | apagar la EC2 al terminar | sin marcar, si quieres ver Grafana |

```bash
gh workflow run run_monitoring_manual.yml -R ana/vantix --ref main -f job=run_monitoring \
  -f ingest_date=2025-06-30 -f snapshot_date=2025-06-29
```

1. El **Summary** de la corrida muestra el resultado y el enlace al dashboard.
2. Entra a Grafana: usuario `admin`, contraseña con `cd monitorization && make password`.
3. Para decidir qué hacer con una alerta: [guía de evaluación](../monitorization/doc/monitorization_arch.md#6-guía-de-evaluación-para-el-especialista-next-steps).
4. 💰 Apaga la EC2: `cd monitorization && make stop`.

| Si ves esto… | Casi siempre es… |
|---|---|
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | AWS no confía en tu repo ([Paso 4 de entrenamiento](entrenamiento.md#paso-4--autorizar-tu-repo-en-aws-oidc) y después el [Paso 3](#paso-3--levantar-el-monitoreo)), o no se lanzó desde `main` |
| `Could not load credentials` o un valor vacío | faltan variables: [Paso 4](#paso-4--conectar-github-con-el-monitoreo) |
| `No existe la EC2` | el servidor no está creado: [Paso 3](#paso-3--levantar-el-monitoreo) |
| `No hay benchmark para el champion` | falta el [Paso 5](#paso-5--construir-el-benchmark), o se promovió otro champion |
| No llegan correos | el correo no está confirmado: [Paso 3](#paso-3--levantar-el-monitoreo) |
