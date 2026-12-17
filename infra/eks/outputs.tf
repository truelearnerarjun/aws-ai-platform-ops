output "cluster_name" {
  value = aws_eks_cluster.this.name
}

output "kubeconfig_command" {
  description = "Point kubectl at the cluster (uses a dedicated context name)."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${aws_eks_cluster.this.name} --alias ${aws_eks_cluster.this.name}"
}

output "helm_install_command" {
  description = "Deploy the app from the platform's ECR repository with the Helm chart."
  value       = "helm upgrade --install aiops k8s/aiops-app --kube-context ${aws_eks_cluster.this.name} -n aiops --create-namespace --set image.repository=${local.p.ecr_repository_url} --set image.tag=<git-sha> --wait --rollback-on-failure"
}
