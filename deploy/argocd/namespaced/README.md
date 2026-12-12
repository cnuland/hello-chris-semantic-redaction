# Namespace-scoped GitOps

Use this when you can't create Applications in the cluster's shared Argo CD (for
example, you only own one project). It needs the OpenShift GitOps operator or the
upstream argocd-operator installed on the cluster, plus rights in your namespace.

```bash
NS=<your-namespace>
oc apply -n $NS -f deploy/argocd/namespaced/argocd.yaml
oc wait -n $NS --for=jsonpath='{.status.phase}'=Available argocd/hcsr-gitops --timeout=300s
sed "s/REPLACE_WITH_YOUR_NAMESPACE/$NS/" deploy/argocd/namespaced/application.yaml | oc apply -n $NS -f -
oc get -n $NS applications.argoproj.io hello-chris-semantic-redaction    # Synced / Healthy
```

On plain Kubernetes, change `source.path` to `deploy/base`.
Use the full resource name `applications.argoproj.io`: some clusters also serve
`applications.app.k8s.io`, so a bare `application` can resolve to the wrong API.

**Troubleshooting.** If the application controller is OOM-killed, raise
`spec.controller.resources` in `argocd.yaml`: it caches every resource in the
namespace, not just this app's, so busy shared namespaces need more memory. If an
admission webhook then rejects the StatefulSet update as immutable, delete
`statefulset/hcsr-gitops-application-controller`. The operator recreates it.
