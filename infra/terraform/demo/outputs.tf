output "instance_id" { value = aws_instance.host.id }
output "artifacts_bucket" { value = aws_s3_bucket.artifacts.bucket }
output "ssm_staging_bucket" { value = aws_s3_bucket.ssm_staging.bucket }
output "ecr_repositories" { value = { for k, r in aws_ecr_repository.repo : k => r.repository_url } }
output "runtime_parameter_path" { value = local.param_path }
output "port_forward_command" {
  value = "aws ssm start-session --target ${aws_instance.host.id} --document-name AWS-StartPortForwardingSession --parameters portNumber=8080,localPortNumber=8080"
}
