# Remote Streamable HTTP deployment

din-agent supports stdio for local MCP clients and stateless Streamable HTTP at
`/mcp` for remote clients. The HTTP mode requires a bearer token. This repository
contains a Docker image, Kubernetes manifests, and an opt-in GitHub Actions workflow;
it does not provision a cluster, TLS certificate, DNS, Kubernetes Secret, or cloud
credentials.

## Run locally with Docker

Build the Python 3.12 image:

```sh
docker build -t din-agent:local .
```

Run it with a strong, locally generated token and a reachable public subgraph URL:

```sh
docker run --rm --name din-agent \
  -p 8080:8080 \
  -e DIN_AGENT_BEARER_TOKEN='<locally-generated-token>' \
  -e DIN_AGENT_ALLOWED_HOSTS='localhost:8080' \
  -e DIN_AGENT_ALLOWED_ORIGINS='http://localhost:8080' \
  -e DIN_SUBGRAPH_URL='<your-subgraph-query-url>' \
  -e DIN_SUBGRAPH_NETWORK='sepolia_op_devnet' \
  din-agent:local
```

The server is available at `http://localhost:8080/mcp`. Requests need
`Authorization: Bearer <token>`. For example, an unauthenticated request should
receive `401`; an MCP client must send the bearer token on its HTTP requests. Do
not use plain HTTP outside a trusted local environment: terminate TLS at the
reverse proxy or Kubernetes ingress.

`DIN_AGENT_ALLOWED_HOSTS` is a comma-separated exact Host allowlist;
`DIN_AGENT_ALLOWED_ORIGINS` is a comma-separated exact Origin allowlist. For a
non-loopback bind such as Docker/Kubernetes `0.0.0.0`, at least one allowed host
is mandatory. Keep these lists narrow to the actual DNS names/origins used by
clients. DNS-rebinding protection remains enabled.

## Kubernetes

The sample in `deploy/kubernetes/` runs two stateless replicas behind a
ClusterIP Service and TLS Ingress. The image runs as UID/GID 10001 with a
read-only root filesystem, dropped Linux capabilities, and resource requests
and limits. The Ingress example assumes the nginx ingress controller and a TLS
Secret named `din-agent-tls` already exist.

Before applying the manifests:

1. Replace `mcp.example.com` in `configmap.yaml` and `ingress.yaml` with the
   public hostname. Set the exact matching host and HTTPS origin allowlists.
2. Set `DIN_SUBGRAPH_URL` to the reachable query endpoint for your deployment.
   The sample ConfigMap URL is deliberately a placeholder.
3. Replace `ghcr.io/owner/din-agent:latest` in `deployment.yaml` with the
   published image, or use the workflow below to apply its immutable SHA tag.
4. Create `din-agent-auth` in namespace `din-agent` with key `bearer-token`.
   Optionally create `din-agent-rpc` with key `rpc-url` for the chain-head
   freshness check. These Secrets are intentionally not represented in source
   control; create them through the cluster's secret manager or an approved
   secret-sync mechanism.
5. Provision DNS, the ingress controller, and `din-agent-tls` before exposing
   the service. Ensure ingress enforces TLS; bearer tokens must not traverse
   plaintext external connections.

The Service load-balances across replicas. Streamable HTTP is configured
statelessly so requests do not depend on process-local sessions or sticky
sessions. The TCP probes only check that the server socket is accepting
connections; monitor application responses and subgraph freshness separately.

If GHCR does not allow the cluster to pull the package anonymously, configure
an `imagePullSecret` in the namespace using your platform's secret management.

## GitHub Actions

`.github/workflows/ci.yml` builds the image on pull requests and pushes to
`master`. `.github/workflows/deploy-remote.yml` is manual (`workflow_dispatch`)
and publishes an image tagged with the commit SHA. Its `deploy` input defaults
to false; set it true only after preparing the cluster described above. For
security, publishing and deployment are limited to the `master` branch. For
deployment, add the base64-encoded kubeconfig as the GitHub Actions secret
`KUBECONFIG_B64`. The workflow applies the checked-in Kubernetes resources,
sets the image to the immutable SHA tag, and waits for rollout. Limit that
kubeconfig to the namespace and actions required for this app. No cloud
credentials or bearer/RPC tokens belong in the repository.

## Cost and free-tier caveat

This is Kubernetes deployment scaffolding, not an always-free hosting setup.
For example, AWS EKS charges for the Kubernetes control plane; AWS lists a
standard-support cluster fee of **$0.10 per cluster-hour** (about **$73/month**
at 730 hours), before worker compute, storage, load balancers/public IPv4, and
network usage. AWS currently advertises up to **$200 in credits over six months**
for eligible new customers, subject to eligibility and changing terms. Credits
are temporary and do not make a continuously running EKS cluster free. Review
the current [EKS pricing](https://aws.amazon.com/eks/pricing/) and
[AWS Free Tier](https://aws.amazon.com/free/) details before provisioning.

## Resume bullet draft

> Built a remotely deployable DIN DevNet MCP service with authenticated,
> stateless Streamable HTTP, a non-root Python 3.12 container, and Kubernetes
> deployment automation; designed replica-safe load balancing and secret-based
> configuration.

This describes the implementation and deployment scaffolding only; it does not
claim that a cloud service was provisioned or deployed.
