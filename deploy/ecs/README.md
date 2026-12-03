# Deploying TraceLens on ECS Fargate

Three task definitions share one image (built from the repository `Dockerfile`):

| File | Runs | Count | Purpose |
| --- | --- | --- | --- |
| `api-task-definition.json` | uvicorn, jobs **off** | 2+ behind an ALB | Ingest, queries, WebSocket stream |
| `worker-task-definition.json` | uvicorn, jobs **on** | 1 | Alert evaluation, anomaly detection, webhooks, retention purge |
| `migrate-task-definition.json` | `alembic upgrade head` | run once per release | Schema migration before the API rolls |

The worker is the same application with `TRACELENS_ALERTING_ENABLED=true` and
`TRACELENS_RETENTION_ENABLED=true`; it still serves HTTP (so health checks work) but is not
registered with the load balancer. Running more than one worker is safe, since every tick takes a
PostgreSQL advisory lock and the losers skip, but one is enough.

These files have not been deployed to a real AWS account from this repository. They are validated
structurally by `tests/unit/test_deploy_assets.py` (valid JSON, every `TRACELENS_*` variable is a
real setting, secrets are not inlined, health checks present) and follow the shipped Compose
layout, which carries the same environment.

## Before the first deploy

1. Replace `ACCOUNT_ID`, `REGION` and `TAG` in the three files (`sed -i` or your templating tool).
2. Create the secrets: `tracelens/database-url` (see `../rds/README.md`) and
   `tracelens/admin-token` (`openssl rand -base64 32`) in Secrets Manager, and the
   `/tracelens/redis-url` SSM parameter (`redis://<elasticache-endpoint>:6379/0`, an ElastiCache
   Redis with cluster mode off; it only carries the live-stream fan-out, so the smallest node is
   fine and no persistence is needed).
3. IAM: `tracelens-task-execution` needs `AmazonECSTaskExecutionRolePolicy` plus
   `secretsmanager:GetSecretValue` / `ssm:GetParameters` on those ARNs and `logs:CreateLogGroup`.
   `tracelens-task` needs nothing today (the application calls no AWS API).
4. Networking: tasks in private subnets; security group allows 8000 from the ALB only, and the
   RDS/ElastiCache security groups allow 5432/6379 from the task security group.
5. ALB target group: protocol HTTP, port 8000, health check path `/ready` (200 only when the
   database answers), deregistration delay 30 s, **stickiness off**; the WebSocket stream needs
   idle timeout >= `TRACELENS_STREAM_HEARTBEAT_SECONDS` (default 30 s; set the ALB idle timeout
   to 60 s or more). The listener should be HTTPS with an ACM certificate.

## Release procedure

```bash
REGION=eu-west-1 CLUSTER=tracelens
aws ecs register-task-definition --region $REGION --cli-input-json file://deploy/ecs/migrate-task-definition.json
aws ecs register-task-definition --region $REGION --cli-input-json file://deploy/ecs/api-task-definition.json
aws ecs register-task-definition --region $REGION --cli-input-json file://deploy/ecs/worker-task-definition.json

# 1. Snapshot, then migrate (one-off task; wait for it and check its exit code).
aws rds create-db-snapshot --db-instance-identifier tracelens --db-snapshot-identifier tracelens-pre-$(date +%Y%m%d%H%M)
TASK=$(aws ecs run-task --region $REGION --cluster $CLUSTER --launch-type FARGATE \
  --task-definition tracelens-migrate \
  --network-configuration "awsvpcConfiguration={subnets=[subnet-REPLACE],securityGroups=[sg-REPLACE]}" \
  --query 'tasks[0].taskArn' --output text)
aws ecs wait tasks-stopped --region $REGION --cluster $CLUSTER --tasks "$TASK"
aws ecs describe-tasks --region $REGION --cluster $CLUSTER --tasks "$TASK" \
  --query 'tasks[0].containers[0].exitCode'   # must print 0

# 2. Roll the API (first time: create-service with the ALB target group; afterwards update-service).
aws ecs update-service --region $REGION --cluster $CLUSTER --service tracelens-api \
  --task-definition tracelens-api --force-new-deployment
aws ecs wait services-stable --region $REGION --cluster $CLUSTER --services tracelens-api

# 3. Roll the worker.
aws ecs update-service --region $REGION --cluster $CLUSTER --service tracelens-worker \
  --task-definition tracelens-worker --force-new-deployment
```

Create the services once with `aws ecs create-service ... --desired-count 2 --load-balancers
targetGroupArn=...,containerName=api,containerPort=8000 --deployment-configuration
minimumHealthyPercent=100,maximumPercent=200 --health-check-grace-period-seconds 30` for the API,
and `--desired-count 1` without a load balancer for the worker. Enable the deployment circuit
breaker with rollback so a task that never passes `/ready` reverts the deployment.

## Autoscaling

Scale the API service on `ECSServiceAverageCPUUtilization` at 60 % (min 2, max 10). Each task
handles the ingest volume listed in `docs/capacity.md`; CPU is the first resource to saturate
because request handling is JSON validation plus one `INSERT`. Do not scale the worker.

## Rollback

* Application: `aws ecs update-service --task-definition tracelens-api:<previous revision>`.
* Schema: migrations are reversible (`alembic downgrade -1` through the migrate task with an
  overridden command), but prefer rolling the application back to a revision that works with
  the current schema; downgrade only if the new migration is itself the problem.
