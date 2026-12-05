# Sistema de Inferencia

Pipeline `vantix-inference` en SageMaker: toma un lote de apuestas, calcula las features de cada cliente y le asigna un
segmento con el modelo `@champion`. **No entrena**: usa el modelo que se promovió. MLflow puede estar apagado.


## 1. Componentes

| Componente | Qué es |
|---|---|
| **Fuente de datos** | Las apuestas, por lote (`raw/`); la misma que usa el entrenamiento |
| **Modelo en uso** | El paquete del `@champion` que publicó el entrenamiento (`models/champion/`) |
| **Motor de inferencia** | SageMaker: calcula las features y asigna el segmento de cada cliente (`Score`: SageMaker job, i.e. inference job) |
| **Almacén de scores** | El segmento de cada cliente por fecha de corrida (`scores/`) |
| **Programador** | La corrida semanal automática (apagada por defecto) |

### 1.1. Recursos de AWS asignados a cada componente

| Componente | Recursos de AWS |
|---|---|
| **Fuente de datos** | 1. S3 `vantix-<cuenta>-data/raw/` (versionado, cifrado, sin acceso público) |
| **Modelo en uso** | 1. S3 `vantix-<cuenta>-data/models/champion/` |
| **Motor de inferencia** | 1. SageMaker Pipelines (`vantix-inference`)<br>2. Processing job `ml.t3.xlarge` (contenedor scikit-learn 1.4-2, red administrada por SageMaker)<br>3. S3 `vantix-<cuenta>-data/pipelines/` (código del job)<br>4. IAM: rol de ejecución `vantix-inference-exec`<br>5. CloudWatch Logs `/aws/sagemaker/ProcessingJobs` |
| **Almacén de scores** | 1. S3 `vantix-<cuenta>-scores/scores/` (versionado, cifrado, sin acceso público)<br>2. Bucket policy de solo lectura para la API de campañas (solo si se indica su rol) |
| **Programador** | 1. EventBridge Scheduler `vantix-inference-weekly` (lunes 06:00 UTC)<br>2. IAM: rol `vantix-inference-scheduler` (solo puede lanzar `vantix-inference`) |

## 2. Función de cada componente

| Componente | Función |
|---|---|
| **Fuente de datos** | Entrega el lote de apuestas que se va a puntuar. La inferencia solo la lee. |
| **Modelo en uso** | Entrega los 4 archivos del modelo promovido: el preparador, el modelo, los nombres de los grupos y su ficha. La inferencia lo lee sin depender de MLflow. |
| **Motor de inferencia** | Ejecuta la inferencia bajo demanda: enciende el cómputo, corre un único paso (`Score`: SageMaker job, i.e. inference job) y lo apaga. Calcula las features RFM de cada cliente con el mismo código del entrenamiento y le asigna su segmento. |
| **Almacén de scores** | Guarda los segmentos de cada corrida en su propia carpeta, con un resumen de lo que se usó. `latest.json` apunta siempre a la corrida más reciente, que es lo que lee la API de campañas. |
| **Programador** | Lanza la inferencia cada semana sin intervención, con fechas `auto`. Se crea apagado y solo tiene sentido si cada semana llega un lote nuevo. |

## 4. Pipeline de Inferencia

### 4.1. Cómo está construido el pipeline

Igual que en el entrenamiento, hay **dos niveles**:

**1. Pipeline de SageMaker: la orquestación (es código)**

Está en `pipeline_sagemaker.py` y tiene **un solo paso**, `Score` (SageMaker job, i.e. inference job), que ejecuta `steps/score.py` en un Processing job.
El script lee y escribe en S3 por su cuenta, para escribir `latest.json` al final y solo si todo salió bien.

**2. Pipeline de scikit-learn: la preparación de datos (es un artefacto)**

No se entrena aquí: se **carga** del `@champion` (`preprocessor.pkl`) y se aplica tal cual (solo `transform`, nunca
`fit`). Así los datos se preparan exactamente como en el entrenamiento.

**Qué es código y qué es artefacto**

| Pieza | Tipo | Dónde vive |
|---|---|---|
| Orquestación (SageMaker Pipeline) | Código | `pipeline_sagemaker.py` |
| Puntuación | Código | `steps/score.py` |
| Validación, limpieza y features RFM | Código (el mismo del entrenamiento) | `common/validate.py`, `common/features.py` |
| Preparador de datos y modelo KMeans | Artefactos `preprocessor.pkl` y `model.pkl` | `models/champion/` |
| Nombres de los grupos y ficha del modelo | Artefactos `segment_map.json` y `manifest.json` | `models/champion/` |

**Puntos clave**

- Cambiar de modelo **no requiere desplegar**: la siguiente corrida usa el `@champion` vigente.
- El código compartido (`common/`) es el mismo para entrenar y puntuar. Por eso un cambio ahí no se despliega solo (ver 5.4).

### 4.2. Score (SageMaker job, i.e. inference job)

1. **Fechas:** si vienen como `auto`, usa el último lote de `raw/`, la fecha de hoy como `scoring_date` y el día
   anterior como `snapshot_date`.
2. **Ingesta:** carga el lote de apuestas desde `raw/ingest_date=<fecha>/`.
3. **Validación:** las mismas reglas que en el entrenamiento. Además exige que el lote llegue hasta `snapshot_date`; si
   no, la *Recency* (días desde la última apuesta) saldría inflada para todos.
4. **Limpieza:** quita duplicados y columnas que no se usan.
5. **Features RFM:** calcula los 5 números de cada cliente en la ventana de días indicada (debe ser la misma del
   entrenamiento).
6. **Carga del modelo:** lee los 4 archivos del `@champion` y comprueba que sean coherentes entre sí (mismo k en el
   modelo, la ficha y los nombres).
7. **Puntuación:** prepara las features con `preprocessor.pkl`, el modelo asigna el grupo y se le pone su nombre.
8. **Validación de la salida:** un score por cliente, sin repetidos, sin vacíos y con grupos dentro de 0..k-1.
9. **Escritura:** guarda `scores.parquet` y `summary.json` en `scores/scoring_date=<fecha>/`, y al final actualiza
   `latest.json`.

## 5. MLOps – Sistema de inferencia

### 5.1. Orquestación y ejecución

- **Cómo se inicia:** desde GitHub Actions, con el workflow `batch_inference_manual`. Una persona lo lanza y otra lo
  aprueba antes de que empiece a gastar.
- **Manual o automática:** manual por defecto. Opcionalmente, el programador la lanza cada lunes 06:00 UTC, **sin
  aprobación**, con fechas `auto` y sin reintentos.
- **Desplegar y ejecutar son pasos separados:** `deploy_inference` actualiza el pipeline; `batch_inference_manual` solo
  lo ejecuta. Cada uno usa su propio rol: el que ejecuta no puede cambiar el pipeline, así una corrida no deshace un
  rollback de código.

### 5.2. Versionamiento y reproducibilidad

- **Código:** vive en git. Cada corrida anota el *commit* de la inferencia y el del entrenamiento que produjo el modelo.
- **Datos de entrada:** se lee un lote fijo (`raw/ingest_date=<fecha>/`) y se anota su huella digital (*hash*).
- **Modelo:** se anotan su versión, su *Run ID* y su k.
- **Salida:** cada corrida queda en su carpeta (`scoring_date=<fecha>/`) y el bucket es versionado. Con el mismo lote,
  fechas y modelo, el resultado es idéntico (lo comprueba un test).

### 5.3. Trazabilidad de cada corrida

La inferencia **no usa MLflow**. Su registro es `summary.json`, junto a los scores: lote, fechas y ventana usados, hash de
los datos, versión y Run ID del modelo, commits de entrenamiento e inferencia, cuántos clientes hubo en cada segmento y
cuánto tardó.

### 5.4. CI/CD

- **Validaciones automáticas:** en cada PR y en cada cambio a `main`, GitHub revisa el estilo del código (*lint*), corre
  las pruebas y valida la infraestructura (*Terraform*).
- **Pruebas de la inferencia:** cubren la corrida completa, que el resultado se repita, las fechas `auto`, el lote
  desactualizado, un `@champion` incoherente o incompleto y la exportación del `@champion` al promover.
- **Despliegue:** `deploy_inference` se lanza solo al mergear cambios en `pipelines/inference/` (excepto `setup/` y
  `.md`), y espera aprobación. Los cambios en `pipelines/common/` **no** se despliegan solos: afectan también al
  entrenamiento, así que primero se reentrena y se promueve, y después se despliega a mano.
- **Rollback de código:** se lanza `deploy_inference` a mano con `ref` = el commit anterior (está en `summary.json`).

### 5.5. Gestión de artefactos y modelos

- **Qué modelo usa:** solo el de `models/champion/`. Si falta un archivo o no son coherentes entre sí, la corrida falla
  antes de puntuar.
- **Cambio o rollback de modelo:** se hace en el entrenamiento (`promote_best_model_manual` o `rollback_model_manual`). La
  inferencia no se toca.
- **Salida:** `scores.parquet` (cliente, grupo, nombre del segmento, versión del modelo y fecha) y `summary.json` por
  corrida, más `latest.json`. 🚨 Cada corrida actualiza `latest.json`, también una de prueba.

# Setup del sistema

La guía va del Paso 0 al 6, en orden. Los pasos 1 al 3 preparan todo y se hacen **una sola vez**, con los scripts de
[`setup/`](../pipelines/inference/setup/). Los pasos 4 y 5 se repiten cuando cambia el código o hay que puntuar.

| Paso | Qué se logra | Cómo | Dónde actúa |
|---|---|---|---|
| [0](#paso-0--completar-el-setup-de-entrenamiento) | Todo lo compartido y un `@champion` | guía de entrenamiento | — |
| [1](#paso-1--comprobar-los-requisitos) | Saber que no falta nada | `paso1.sh` | solo lee |
| [2](#paso-2--levantar-la-infraestructura) | Bucket de scores, rol y scheduler apagado | `paso2.sh` | AWS |
| [3](#paso-3--conectar-github-con-la-infraestructura) | GitHub sabe a qué AWS conectarse | `paso3.sh` | GitHub |
| [4](#paso-4--desplegar-el-pipeline) | Pipeline en SageMaker | GitHub Actions | AWS |
| [5](#paso-5--puntuar) | Segmento de cada cliente | GitHub Actions | AWS 💰 |
| [6](#paso-6--corrida-semanal-opcional) | Corrida semanal automática | `paso6.sh` | AWS 💰 |

💰 = cobra mientras corre.

## Camino rápido: los pasos 1 al 3 con un comando

Después del [Paso 0](#paso-0--completar-el-setup-de-entrenamiento), con el mismo `.env`:

```bash
make inference-up
```

Informa, pide una confirmación y corre los pasos en orden. Si falta el `@champion` o algo del entrenamiento, se detiene y
dice qué correr. Repetirlo continúa donde quedó.

| Comando | Qué hace |
|---|---|
| `make inference-check` | solo lee: qué está listo y qué falta |
| `make inference-down` | apaga la corrida semanal; no borra nada |

Sigue en el [Paso 4](#paso-4--desplegar-el-pipeline). Lo de abajo explica cada paso; sus `paso*.sh` hacen lo mismo uno por
uno y se conservan como respaldo.

## Paso a paso

**Cómo se comportan los scripts:** igual que los de entrenamiento. Revisan, muestran qué falta, preguntan `[y/n]` y
comprueban el resultado. Sin una `y` no cambian nada, repetirlos es seguro y no piden credenciales.

Los comandos se corren **desde la raíz del repo**. Si tu perfil de AWS no se llama `vantix`, agrega `--profile=NOMBRE`.

### Paso 0 · Completar el setup de entrenamiento

**Por qué:** la inferencia reutiliza sus herramientas, sesiones, infraestructura y datos, y necesita un modelo promovido.

Completa los pasos 0 al 13 de [`pipelines/training/README.md`](entrenamiento.md).

### Paso 1 · Comprobar los requisitos

**Por qué:** es más fácil corregir lo que falta ahora que entender un error a mitad de camino.

```bash
bash pipelines/inference/setup/paso1.sh
```

**Qué hace:** solo lee. Comprueba GitHub, AWS, que el `@champion` tenga sus 4 archivos y que haya datos en `raw/`. Si
falta algo, dice qué paso correr.

### Paso 2 · Levantar la infraestructura

**Por qué:** los scores van a un bucket propio, separado de los datos. Así quien los consume no necesita acceso a las
apuestas.

```bash
bash pipelines/inference/setup/paso2.sh
```

**Qué hace:** aplica `infra/shared` y después `infra/inference`, mostrando los cambios de cada uno.

| Recurso | Archivo | Permisos |
|---|---|---|
| Bucket `vantix-<cuenta>-scores` (versionado, cifrado, privado) | `infra/inference/main.tf` | — |
| Rol `vantix-inference-exec` (lo usa el job) | `infra/inference/main.tf` | leer `raw/` y `models/champion/`, escribir scores, jobs de SageMaker, imagen sklearn de ECR, logs |
| Scheduler `vantix-inference-weekly` y su rol | `infra/inference/main.tf` | solo lanzar `vantix-inference` |
| Roles `vantix-github-deploy-inference` y `vantix-github-batch-inference` | `infra/shared/github.tf` | uno solo despliega el pipeline; el otro solo lo ejecuta |

El scheduler se crea **apagado**. Si ya existe, el script lo deja como está.

### Paso 3 · Conectar GitHub con la infraestructura

**Por qué:** los workflows de inferencia necesitan 4 variables más en `production`; el setup de entrenamiento solo carga
las suyas. No son secretos.

```bash
bash pipelines/inference/setup/paso3.sh
```

**Qué hace:** lee los valores de la infraestructura, los guarda en GitHub y comprueba que AWS confía en tu repo.

### Paso 4 · Desplegar el pipeline

**Por qué:** crea en SageMaker el pipeline con el código de `main`. Solo lo despliega, no lo ejecuta: así desplegar y
puntuar son decisiones separadas.

1. **Actions** → **deploy_inference** → **Run workflow** → `ref` = `main`.
2. Ábrela → **Review deployments** → marca `production` → **Approve and deploy**.

Lo mismo desde la terminal (cambia `ana/vantix` por tu repo; igual se aprueba en la web):

```bash
gh workflow run deploy_inference.yml -R ana/vantix --ref main -f ref=main
gh run watch -R ana/vantix     # opcional: elige la corrida y síguela
```

`--ref` es la rama de donde sale el workflow; `-f ref`, el código que se despliega.

Después se lanza solo al mergear cambios en `pipelines/inference/` (excepto `setup/` y archivos `.md`), y también espera
aprobación. Para volver a un código anterior, lánzalo a mano con `ref` = ese commit.

### Paso 5 · Puntuar

**Por qué con fechas explícitas:** `auto` usa el último lote y la fecha de hoy. Con datos históricos la corrida falla,
porque exige que el lote llegue hasta `snapshot_date`.

1. **Actions** → **batch_inference_manual** → **Run workflow**, con la rama `main`:

   | Campo | Qué es | Con el dataset de la guía |
   |---|---|---|
   | `ingest_date` | lote que se puntúa | `2025-04-30` |
   | `snapshot_date` | día de corte de las features | `2025-04-30` |
   | `scoring_date` | fecha con la que se guardan los scores | `2025-05-01` |
   | `window_days` | días hacia atrás; **el mismo que se usó al entrenar** | `30` |

2. Apruébala igual que en el [Paso 4](#paso-4--desplegar-el-pipeline). Tarda unos 3 min.
3. El **Summary** muestra `Succeeded` y el contenido de `latest.json`.

**Salida**, en `s3://vantix-<cuenta>-scores/scores/`:

| Archivo | Qué es |
|---|---|
| `scoring_date=<fecha>/scores.parquet` | el segmento de cada cliente |
| `scoring_date=<fecha>/summary.json` | datos, modelo y commit usados, y conteos |
| `latest.json` | apunta a los scores más recientes; lo lee la API de campañas |

🚨 Cada corrida actualiza `latest.json`, también una de prueba.

| Si ves esto… | Casi siempre es… |
|---|---|
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | AWS no confía en tu repo: [Paso 4 de entrenamiento](entrenamiento.md#paso-4--autorizar-tu-repo-en-aws-oidc) y después el [Paso 2](#paso-2--levantar-la-infraestructura) |
| `Could not load credentials` o un valor vacío | faltan variables: [Paso 3](#paso-3--conectar-github-con-la-infraestructura) |
| El pipeline `vantix-inference` no existe | falta desplegarlo: [Paso 4](#paso-4--desplegar-el-pipeline) |
| `datos desactualizados` | el lote no llega hasta `snapshot_date`: revisa las fechas de este paso |
| `ResourceLimitExceeded` | cuota de cómputo de AWS SageMaker: [Paso 6 de entrenamiento](entrenamiento.md#paso-6--environment-production-y-cuota-de-cómputo-de-aws-sagemaker) |

### Paso 6 · Corrida semanal (opcional)

**Por qué es opcional:** solo sirve si cada semana llega un lote nuevo a `raw/`. Corre **sin aprobación** y con `auto`.

```bash
bash pipelines/inference/setup/paso6.sh --estado=on      # cada lunes 06:00 UTC
bash pipelines/inference/setup/paso6.sh --estado=off
```

**Qué hace:** para encenderla exige que la última corrida haya terminado bien y muestra qué lote usaría. Apagarla nunca
se bloquea.

Lo mismo con `make schedule-on` (pregunta antes) y `make schedule-off`. Volver a correr `make inference-up` o `paso2.sh`
no cambia su estado.
