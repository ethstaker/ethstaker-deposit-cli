class ValidationError(Exception):
    ...


class KeystoreCheckError(Exception):
    '''
    The keystore at the path given, just written, does not read back as the key it was written for.
    '''


class KeysDifferError(Exception):
    '''
    Two builds of the same key gave different results: a hardware fault.
    '''


class MultiLanguageError(Exception):
    def __init__(self, languages: list[str]):
        self.languages = languages
        message = f"Multiple valid languages found: {', '.join(languages)}"
        super().__init__(message)
