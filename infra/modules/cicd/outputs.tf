output "pipeline_name" {
  value = aws_codepipeline.this.name
}

output "connection_arn" {
  value = aws_codestarconnections_connection.github.arn
}

output "connection_status" {
  description = "PENDING until someone clicks 'Update pending connection' in the console."
  value       = aws_codestarconnections_connection.github.connection_status
}

output "demo_project_name" {
  value = aws_codebuild_project.demo.name
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}
