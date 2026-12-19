from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr, StringConstraints

LdapScope = Literal["router", "classroom"]
DirectoryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]


class LdapProfileInput(BaseModel):
    host: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True,
                                           pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$")]
    port: int = Field(default=636, ge=1, le=65535)
    base_dn: DirectoryText
    bind_user: DirectoryText
    password: SecretStr | None = None
    ca_pem: str = Field(default="", max_length=65536)

    def wire(self):
        return {**self.model_dump(exclude={"password"}),
                "password": self.password.get_secret_value() if self.password else None}
