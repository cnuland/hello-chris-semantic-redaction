# Namespace-scoped GitOps

Use this when you can't create Applications in `openshift-gitops`:

```bash
oc project <ns>
oc apply -f deploy/argocd/namespaced/argocd.yaml          # the operator starts an instance in <ns>
oc wait --for=jsonpath='{.status.phase}'=Available argocd/hcsr-gitops --timeout=300s
# edit application.yaml: destination.namespace (and source.path, if you made your own overlay)
oc apply -f deploy/argocd/namespaced/application.yaml
oc get application hello-chris-semantic-redaction -w     # Synced / Healthy
```

UI: `oc get route hcsr-gitops-server -o jsonpath='{.spec.host}'` (log in with OpenShift).
