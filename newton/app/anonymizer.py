from presidio_analyzer import AnalyzerEngine
from presidio_anonymizer import AnonymizerEngine


class LocalAnonymizer:
    def __init__(self):
        self.analyzer = AnalyzerEngine()
        self.anonymizer = AnonymizerEngine()

    def sanitize(self, text: str, language: str = "pl") -> str:
        try:
            res = self.analyzer.analyze(text=text, language=language)
        except Exception:
            res = self.analyzer.analyze(text=text, language="en")
        return self.anonymizer.anonymize(text=text, analyzer_results=res).text
