# PostgreSQL for transactions, analyst verdicts, retrain jobs and model
# versions: Aurora Serverless v2 that scales to 0 ACU after
# var.db_auto_pause_seconds idle, so an unused demo costs only storage.
#
# The cluster is private (no public address) and the app talks to it through
# the RDS Data API. RDS keeps the master password in Secrets Manager, and the
# Data API reads it from there; it never appears in Terraform or Lambda config.
# The first query after a pause waits ~15 s while the cluster resumes
# (web/db.py retries). The app creates its tables on first use.

resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_rds_cluster" "main" {
  cluster_identifier = local.name
  engine             = "aurora-postgresql"
  engine_mode        = "provisioned"
  engine_version     = "17.12"

  database_name               = "chakravyuh"
  master_username             = "chakravyuh"
  manage_master_user_password = true
  enable_http_endpoint        = true # RDS Data API

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  storage_encrypted      = true

  serverlessv2_scaling_configuration {
    min_capacity             = 0
    max_capacity             = var.db_max_acu
    seconds_until_auto_pause = var.db_auto_pause_seconds
  }

  backup_retention_period = 1
  apply_immediately       = true

  deletion_protection       = var.protect_data
  skip_final_snapshot       = !var.protect_data
  final_snapshot_identifier = "${local.name}-final"
}

resource "aws_rds_cluster_instance" "main" {
  identifier          = "${local.name}-1"
  cluster_identifier  = aws_rds_cluster.main.id
  engine              = aws_rds_cluster.main.engine
  engine_version      = aws_rds_cluster.main.engine_version
  instance_class      = "db.serverless"
  publicly_accessible = false
  apply_immediately   = true
}

locals {
  db_secret_arn = aws_rds_cluster.main.master_user_secret[0].secret_arn
}

# Lets a Lambda role run SQL through the Data API.
data "aws_iam_policy_document" "data_api" {
  statement {
    sid = "DataApi"
    actions = [
      "rds-data:ExecuteStatement",
      "rds-data:BeginTransaction",
      "rds-data:CommitTransaction",
      "rds-data:RollbackTransaction",
    ]
    resources = [aws_rds_cluster.main.arn]
  }
  statement {
    sid       = "DbCredentials"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.db_secret_arn]
  }
}
