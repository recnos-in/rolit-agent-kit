"""`rolit-kit deploy`: self-hosted only. Migrations first, then image, then manifest."""

from __future__ import annotations

import argparse

from rolit.cli.commands.logs import open_run_store
from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK, UsageError
from rolit.cli.project import ProjectConfig, read_config

MANAGED = ("rolit", "rolit-managed", "managed", "rolit-cloud")

DOCKERFILE = """FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "rolit-agent-kit{extras}"
COPY . /app
CMD ["rolit-kit", "run", "--live"]
"""

MANIFEST = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
  namespace: {namespace}
spec:
  replicas: 1
  selector:
    matchLabels: {{app: {name}}}
  template:
    metadata:
      labels: {{app: {name}}}
    spec:
      containers:
        - name: {name}
          image: {image}
          env:
            - name: ROLIT_API_KEY
              valueFrom:
                secretKeyRef: {{name: {name}-secrets, key: ROLIT_API_KEY}}
{dsn_env}"""

DSN_ENV = """            - name: {var}
              valueFrom:
                secretKeyRef: {{name: {name}-secrets, key: {var}}}
"""


def manifest_for(cfg: ProjectConfig, image: str, namespace: str) -> str:
    """References secrets by name only. No key or DSN value is ever written to a manifest."""
    dsn = (
        DSN_ENV.format(var=cfg.store_dsn_env, name=cfg.name) if cfg.store_kind == "postgres" else ""
    )
    return MANIFEST.format(name=cfg.name, namespace=namespace, image=image, dsn_env=dsn)


class DeployCommand:
    name, help = "deploy", "Build an image and generate a Kubernetes manifest (self-hosted)"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("--target", default="k8s")
        p.add_argument("--image", help="image reference (default: <name>:<version>)")
        p.add_argument("--namespace", default="default")
        p.add_argument("--build", action="store_true", help="run docker build")
        p.add_argument("--apply", action="store_true", help="kubectl apply the manifest")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        if args.target.lower() in MANAGED or args.target.lower().startswith("rolit:"):
            ctx.out.error(
                "Rolit-managed deployment targets are not available. "
                "Use --target k8s to deploy to your own cluster."
            )
            return EXIT_FAILED
        if args.target not in ("k8s", "kubernetes"):
            raise UsageError(f"unknown target {args.target!r}; self-hosted targets: k8s")
        cfg = read_config(ctx.cwd)
        image = args.image or f"{cfg.name}:{cfg.version}"
        out = ctx.cwd / "deploy"
        plan = ["migrate schemas"]
        # 1. Migrations run first so a new image never meets an old schema.
        store = open_run_store(cfg, ctx)
        version = store.migrate()
        ctx.out.info(f"run store schema at version {version}")
        out.mkdir(exist_ok=True)
        extras = "[postgres]" if cfg.store_kind == "postgres" else ""
        (out / "Dockerfile").write_text(DOCKERFILE.format(extras=extras))
        (out / "k8s.yaml").write_text(manifest_for(cfg, image, args.namespace))
        plan += ["write deploy/Dockerfile and deploy/k8s.yaml"]
        if args.build:
            rc = ctx.run_command(
                ["docker", "build", "-f", "deploy/Dockerfile", "-t", image, "."], ctx.cwd
            )
            plan.append(f"docker build -> {image} (exit {rc})")
            if rc != 0:
                ctx.out.error("image build failed")
                return EXIT_FAILED
        if args.apply:
            rc = ctx.run_command(["kubectl", "apply", "-f", "deploy/k8s.yaml"], ctx.cwd)
            plan.append(f"kubectl apply (exit {rc})")
            if rc != 0:
                return EXIT_FAILED
        ctx.out.result(
            {"image": image, "plan": plan, "schema_version": version},
            "\n".join(f"- {s}" for s in plan),
        )
        return EXIT_OK
