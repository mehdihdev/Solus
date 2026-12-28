output "certificate_dns_record" {
  description = "Add this CNAME in Squarespace. The certificate is not issued until you do."
  value = [
    for option in aws_acm_certificate.api.domain_validation_options :
    { host = option.resource_record_name, value = option.resource_record_value }
  ]
}

output "load_balancer" {
  description = "What the api CNAME points at after cutover."
  value       = aws_lb.main.dns_name
}

output "image_repository" {
  value = aws_ecr_repository.api.repository_url
}

output "secrets_to_fill" {
  description = "Give each of these a value before setting image_tag."
  value       = [for name in keys(local.human_secret_names) : aws_secretsmanager_secret.boot[name].name]
}
