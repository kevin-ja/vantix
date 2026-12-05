"""Diagrama de infraestructura del sistema de entrenamiento (README §3).

Mismos componentes y flechas que el diagrama lógico (relacion-componentes.png); cada componente muestra sus
recursos de AWS (tabla §1.1).

    PATH="docs/.tools/graphviz/bin:$PATH" docs/.venv/bin/python pipelines/training/img/infra_entrenamiento.py
    # -> pipelines/training/img/infra_entrenamiento.png
"""
from pathlib import Path

from diagrams import Cluster, Diagram, Edge
from diagrams.aws.compute import EC2, ECR, EC2ElasticIpAddress
from diagrams.aws.management import CloudwatchLogs, SystemsManagerParameterStore
from diagrams.aws.ml import Sagemaker
from diagrams.aws.network import VPC, CloudFront
from diagrams.aws.security import IAMRole
from diagrams.aws.storage import SimpleStorageServiceS3Bucket as Bucket
from diagrams.onprem.compute import Server

OUT = Path(__file__).resolve().parent / "infra_entrenamiento"

GRAPH = {"pad": "0.5", "nodesep": "0.7", "ranksep": "0.9", "fontname": "Helvetica", "splines": "spline",
         "bgcolor": "white"}
NODE = {"fontsize": "12", "fontname": "Helvetica"}
EDGE = {"fontsize": "12", "fontname": "Helvetica", "color": "black", "penwidth": "2"}


def box(fill: str, border: str) -> dict:
    return {"bgcolor": fill, "pencolor": border, "fontname": "Helvetica Bold", "fontsize": "15",
            "labeljust": "l", "style": "rounded", "margin": "14"}


def solid(label: str) -> Edge:
    return Edge(label=label)


def dashed(label: str) -> Edge:
    return Edge(label=label, style="dashed")


with Diagram("", filename=str(OUT), outformat="png", show=False, direction="TB",
             graph_attr=GRAPH, node_attr=NODE, edge_attr=EDGE):

    with Cluster("Fuente de datos", graph_attr=box("#DFF5E1", "#81C784")):
        raw = Bucket("S3 …-data/raw/\nversionado · cifrado")

    with Cluster("Feature Storage", graph_attr=box("#DFF5E1", "#81C784")):
        features = Bucket("S3 …-data/features-rfm/")

    with Cluster("Motor de entrenamiento", graph_attr=box("#FFF3E0", "#F0A35E")):
        with Cluster("SageMaker Pipelines · vantix-training", graph_attr=box("#FFE0B2", "#F0A35E")):
            dp = Sagemaker("1. data_processing\nProcessing job\nml.t3.xlarge")
            mt = Sagemaker("2. model_training\nProcessing job\nml.t3.xlarge")
        code = Bucket("S3 …-data/pipelines/\ncódigo de los jobs")
        role = IAMRole("IAM\nvantix-training-exec")
        logs = CloudwatchLogs("CloudWatch Logs\n/aws/sagemaker/\nProcessingJobs")

    with Cluster("MLflow", graph_attr=box("#DCEEFB", "#7FB5E6")):
        cdn = CloudFront("CloudFront\nHTTPS")
        ec2 = EC2("EC2 t3.small\nDocker · EBS 16 GB\nacceso por SSM")
        eip = EC2ElasticIpAddress("Elastic IP")
        vpc = VPC("VPC por defecto\nSG solo CloudFront")
        ecr = ECR("ECR\nimagen del servidor")
        ssm = SystemsManagerParameterStore("SSM Parameter Store\ncontraseña y clave")
        mlrole = IAMRole("IAM\nrol de la EC2")
        backup = Bucket("S3 …-mlflow/registry/\nrespaldo de la BD")

    with Cluster("Almacén de modelos", graph_attr=box("#EDE7F6", "#B39DDB")):
        artifacts = Bucket("S3 …-mlflow/artifacts/\ntodos los modelos")
        champion = Bucket("S3 …-data/models/champion/\nmodelo en uso")

    inference = Server("Inferencia\n(otro sistema)")

    # Flujo: el mismo del diagrama lógico.
    raw >> solid("lote crudo") >> dp
    dp >> Edge(label="features", constraint="false") >> features
    features >> solid("features") >> mt
    dp >> solid("metadata") >> cdn
    mt >> solid("métricas · modelos") >> cdn
    ec2 >> solid("artefactos") >> artifacts
    artifacts >> dashed("promoción @champion") >> champion
    champion >> dashed("lee el modelo") >> inference

    # Solo para ordenar las cajas (no son flujos): fuentes arriba, como en el diagrama lógico.
    features >> Edge(style="invis") >> dp
    # MLflow en dos filas: lo que recibe tráfico arriba, el resto abajo.
    for top, bottom in ((cdn, ecr), (ec2, ssm), (eip, mlrole), (vpc, backup)):
        top >> Edge(style="invis") >> bottom
