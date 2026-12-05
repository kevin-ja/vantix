# VANTIX · Sistema de ML de segmentación de clientes

## En un minuto

**El problema.** La casa de apuestas tiene clientes muy distintos entre sí: unos apuestan a diario y mucho, otros de vez
en cuando, otros se están yendo. Hoy reciben las mismas promociones, lo que desperdicia presupuesto y deja dinero sobre
la mesa.

**La solución.** VANTIX agrupa automáticamente a los clientes según cómo apuestan: hace cuánto, con qué frecuencia,
cuánto dinero mueven, cuánto le aportan a la empresa y qué tan arriesgadas son sus apuestas. El resultado son segmentos
con nombre de negocio, como *VIP activo*, *Habitual en enfriamiento* o *Inactivo de bajo valor*, para que marketing
diseñe una campaña distinta para cada uno.

**Cómo lo hace, de forma profesional y eficiente:**

- **Actualizado:** cada lote nuevo de apuestas se segmenta en minutos y queda listo para el equipo de campañas.
- **Controlado:** una persona aprueba qué modelo se usa y cada cambio queda registrado; se puede volver atrás en minutos.
- **Vigilado:** el sistema avisa por correo si los datos llegan con errores o si los clientes cambian de comportamiento,
  para decidir a tiempo si hay que reentrenar.
- **Barato:** las máquinas solo se encienden mientras trabajan; el resto del tiempo el costo es mínimo.

**Cómo se mide el éxito:** el beneficio adicional que generan las campañas por segmento frente a un grupo de control que
no las recibe.

## Detalle técnico

Segmenta a los clientes de una casa de apuestas (RFM + `Profit_30d` + `Avg_Odds`, KMeans) en AWS SageMaker, con MLflow
propio, CI/CD en GitHub Actions y monitoreo de datos en Grafana.

Problema de negocio: [`bussines_problem.md`](bussines_problem.md) · Arquitectura: [`docs/training_pipeline_arch.md`](docs/training_pipeline_arch.md)
· [`docs/inference_pipeline_arch.md`](docs/inference_pipeline_arch.md)

## Sistemas

| Sistema | Carpeta | Guía |
|---|---|---|
| Servidor de MLflow | `mlflow_server/` | [`mlflow_server/README.md`](mlflow_server/README.md) |
| Entrenamiento | `pipelines/training/` + `infra/shared`, `infra/training` | [`pipelines/training/README.md`](pipelines/training/README.md) |
| Inferencia (batch) | `pipelines/inference/` + `infra/inference` | [`pipelines/inference/README.md`](pipelines/inference/README.md) |
| Monitorización | `monitorization/` | [`monitorization/README.md`](monitorization/README.md) |

## Arquitectura

### Entrenamiento

SageMaker procesa el lote (`data_processing`), guarda las features por usuario y entrena el modelo (`model_training`).
Todo queda registrado en MLflow, que guarda los modelos en su almacén de artefactos. Detalle:
[`pipelines/training/README.md`](pipelines/training/README.md).

![Sistema de entrenamiento](docs/img/training%20system.png)

### Inferencia

Un único Processing job de SageMaker (`Score`) lee el lote y el modelo `@champion` y escribe el segmento de cada cliente
en el bucket de scores. Se lanza a mano o, opcionalmente, cada semana con EventBridge Scheduler. Detalle:
[`pipelines/inference/README.md`](pipelines/inference/README.md).

![Sistema de inferencia](docs/img/Inference-system.png)

### Monitorización

En una EC2 con Docker Compose, el backend compara el lote nuevo con el benchmark del `@champion`, guarda las métricas en
PostgreSQL y Grafana las muestra y envía las alertas. Detalle: [`monitorization/README.md`](monitorization/README.md).

![Sistema de monitorización](docs/img/monitor%20system.png)


## Estructura

```
pipelines/
  common/        config, io, validate, features, transformers (Winsorizer),
                 storage (local/S3), champion (contrato de models/champion/), orchestration  ← training + inference
  training/
    steps/       data_processing.py (Processing job) · model_training.py (Processing job mientras la cuota de cómputo de AWS SageMaker para Training jobs sea 0)
    evaluation.py · promote.py · pipeline_sagemaker.py · requirements.txt
    setup/       paso1.sh … paso11.sh: preparan todo para entrenar, una sola vez (ver su README)
  inference/
    steps/       score.py (Processing job)
    pipeline_sagemaker.py · requirements.txt
    setup/       paso1.sh … paso3.sh y paso6.sh: preparan la inferencia (ver su README)
infra/
  shared/        S3 de datos + roles OIDC de GitHub + conexión al MLflow propio (URL y contraseña en SSM)
  training/      rol de ejecución del pipeline
  inference/     bucket de scores + rol de ejecución + EventBridge Scheduler (semanal, apagado por defecto)
mlflow_server/   servidor de MLflow propio (EC2 + Docker + Litestream → S3 + CloudFront); autocontenido, ver su README
monitorization/  monitoreo de datos (Data Quality + Data Drift → PostgreSQL → Grafana); infra y CI/CD propios
setup/           make train-up / check / down: run.sh, common/ y los pasos de cada sistema
scripts/         upload_raw.py (Parquet/CSV -> s3://…/raw/ingest_date=…/) · check_data.py · make_synthetic_batch.py
segment_maps/    nombres de los segmentos por champion (<snapshot_date>_k<k>.json)
tests/
```

## CI/CD (GitHub Actions)

| Workflow | Disparo |
|---|---|
| `code_quality_check` | Automático: cada PR y push a `main` (lint, tests, Terraform) |
| `deploy_inference` | Automático: merge con cambios en `pipelines/inference/` (excepto `setup/` y `.md`); manual con `ref` para rollback |
| `train_pipeline_manual` | Manual: reentrenamiento (features + KMeans → MLflow) |
| `promote_best_model_manual` · `rollback_model_manual` | Manual: cambiar `@champion` |
| `batch_inference_manual` | Manual: puntuar con el `@champion` vigente |
| `ci_monitoring` | Automático: tests + `terraform validate` de `monitorization/`; al mergear, imagen del backend a ECR |
| `run_monitoring_manual` | Manual: corre el monitoreo de datos en la EC2 de monitorización (por SSM) |
