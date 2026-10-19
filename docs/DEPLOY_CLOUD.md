# Deploy on a managed cloud

The same image (`Dockerfile`, port 8080, `/health` liveness, `/ready` readiness) runs anywhere containers run. The main differences from the VPS setup:

- **Database/Redis**: use managed Postgres with the `vector` extension (AWS RDS, Cloud SQL, Azure Flexible Server) and managed Redis; set `DATABASE_URL`/`REDIS_URL`.
- **Storage**: containers on Cloud Run/Fargate have ephemeral disks. Either mount a persistent volume (EFS, Filestore, Azure Files) at `/app/storage`, or switch to `STORAGE_BACKEND=s3` with an S3-compatible bucket.
- **Worker**: run the same image as a second service with `celery -A ddi_ai.workers.celery_app worker`. Sandboxes need a Docker daemon, which serverless platforms do not offer: point `DOCKER_HOST` at a dedicated sandbox VM.
- **TLS/DNS**: use the platform's load balancer and managed certificate; it terminates HTTPS and forwards `X-Forwarded-Proto`. Set `FORWARDED_ALLOW_IPS` to the load balancer range.
- **Secrets**: inject from the platform secret store (Secrets Manager, Secret Manager, Key Vault), not an env file in the image.

| Platform | Push and run |
|----------|--------------|
| AWS ECS Fargate | `docker push <acct>.dkr.ecr.<region>.amazonaws.com/ddi-ai:<tag>`, task definition with health check `/health`, ALB target group on 8080 |
| Google Cloud Run | `gcloud run deploy ddi-ai --image <region>-docker.pkg.dev/<proj>/ddi/ddi-ai:<tag> --port 8080 --timeout 900 --memory 4Gi` |
| Azure Container Apps | `az containerapp up --name ddi-ai --image <acr>.azurecr.io/ddi-ai:<tag> --target-port 8080 --ingress external` |

Rollback: redeploy the previous image tag (ECS task definition revision, Cloud Run revision traffic split, Container Apps revision). Monitoring: scrape `/metrics` from inside the VPC, or use the platform's request metrics with the same alert thresholds as `monitoring/alerts.yml` (service down, 5xx > 5%, p99 > 30 s).
