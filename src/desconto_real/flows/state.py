from pydantic import BaseModel, Field


class DescontoRealState(BaseModel):
    uf: str = "RJ"
    coleta_id: int | None = None
    execucao_id: str | None = None
    imoveis_ids: list[int] = Field(default_factory=list)
    candidatos_ids: list[int] = Field(default_factory=list)
    analisados_ids: list[int] = Field(default_factory=list)
    erros: list[str] = Field(default_factory=list)
    rota_resumo: dict[str, int] = Field(default_factory=dict)
    documentos: dict[str, int] = Field(default_factory=dict)
    tokens: int = 0
    alertas_gerados: int = 0
    demo: bool = False
    etapa: str = "inicio"
