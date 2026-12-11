"""Restaura reservas e visitantes para os arquivos de dados originais."""
from .storage import restore

if __name__ == "__main__":
    restore()
    print("Reservas e visitantes restaurados; sessões ADK preservadas.")
