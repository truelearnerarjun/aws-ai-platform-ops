#!/usr/bin/env bash
# Installs the pinned Terraform (and tflint) in CodeBuild. One Terraform version everywhere.
set -euo pipefail

TF_VERSION="${TF_VERSION:-1.14.3}"
TFLINT_VERSION="${TFLINT_VERSION:-v0.59.1}"

case "$(uname -m)" in
  aarch64|arm64) ARCH=arm64 ;;
  *)             ARCH=amd64 ;;
esac

if ! terraform version 2>/dev/null | grep -q "v${TF_VERSION}"; then
  echo "Installing Terraform ${TF_VERSION} (${ARCH})"
  curl -fsSL -o /tmp/tf.zip "https://releases.hashicorp.com/terraform/${TF_VERSION}/terraform_${TF_VERSION}_linux_${ARCH}.zip"
  unzip -oq /tmp/tf.zip -d /usr/local/bin terraform
  rm -f /tmp/tf.zip
fi
terraform version

if [[ "${INSTALL_TFLINT:-false}" == "true" ]] && ! command -v tflint >/dev/null; then
  echo "Installing tflint ${TFLINT_VERSION}"
  curl -fsSL -o /tmp/tflint.zip "https://github.com/terraform-linters/tflint/releases/download/${TFLINT_VERSION}/tflint_linux_${ARCH}.zip"
  unzip -oq /tmp/tflint.zip -d /usr/local/bin tflint
  rm -f /tmp/tflint.zip
fi
