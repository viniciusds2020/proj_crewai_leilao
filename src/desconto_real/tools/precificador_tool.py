from crewai.tools import BaseTool

from desconto_real.domain.precificador import precificar


class PrecificadorTool(BaseTool):
    name: str = "Precificador determinístico"
    description: str = "Consulta estimativa de aquisição sem decisões automáticas."

    def _run(self, lance: float, avaliacao: float, modalidade: str, cidade: str):
        return precificar(lance, avaliacao, modalidade, cidade)
