variable "name" {
  type = string
}

variable "site_dir" {
  description = "Folder with the static console files."
  type        = string
}

variable "api_function_name" {
  type = string
}

variable "api_function_url" {
  description = "https://<id>.lambda-url.<region>.on.aws/"
  type        = string
}
