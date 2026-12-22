# Private network for the database only: two subnets (Aurora needs two
# Availability Zones), no internet gateway, no NAT gateway and no public
# address. Nothing connects to Postgres over the network: the Lambdas run
# outside the VPC and reach the cluster through the RDS Data API (HTTPS,
# IAM-authorised), so they reach Upstash, SQS, S3 and Gemini directly.

resource "aws_vpc" "main" {
  cidr_block           = "10.40.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

resource "aws_subnet" "private" {
  count             = length(local.azs)
  vpc_id            = aws_vpc.main.id
  availability_zone = local.azs[count.index]
  cidr_block        = cidrsubnet(aws_vpc.main.cidr_block, 8, 10 + count.index)
  tags              = { Name = "${local.name}-private-${local.azs[count.index]}" }
}

resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "Chakravyuh Postgres: no inbound; reached through the Data API"
  vpc_id      = aws_vpc.main.id
}
