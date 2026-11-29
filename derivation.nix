{ lib
, python3Packages
}:
python3Packages.buildPythonApplication {

  pname = "secret-santa";
  version = "1.1";

  pyproject = true;

  src = ./.;

  build-system = with python3Packages; [ setuptools ];

  dependencies = with python3Packages; [
    fastapi
    uvicorn
    pydantic
    jinja2
    python-multipart
    # Used both for TLS cert generation at startup and by uvicorn for HTTPS.
    cryptography
  ];

  # There is no test suite in the build; tests run in the dev shell so a rebuild
  # never blocks on them.
  doCheck = false;

  pythonImportsCheck = [ "secretsanta" ];

  meta = with lib; {
    description = "Assigns secret santas and serves each one a private wishlist link";
    license = licenses.mit;
    mainProgram = "secretsanta";
  };
}
