"""Recognize a name while resolving an explicit, pending identity question."""

import re

from xupon.features.people.profiles import normalized


def spoken_identity(text: str) -> str | None:
    """Accept an explicit introduction or a name spelled out and repeated aloud."""
    value = normalized(text).strip(' .!')
    if '?' in value or re.search(r'\b(nao|nunca|talvez|no|not|never|maybe)\b', value):
        return None
    value = re.sub(r'^(?:sim|yes)[, ]+', '', value)
    prefix = re.match(
        r'^(?:(?:my name is|i am|this is|it is|i[’\']m)[\s,]+|(?:eu[\s,]+)?(?:sou(?:\s+eu)?|me chamo|meu nome e|aqui e|e|'
        r'quem esta (?:criando|solicitando) e|quem fala e)[\s,]+|eu[\s,]+)'
        r'(?:(?:o|a)[\s,]+)?', value)
    if prefix:
        value = value[prefix.end():]
    else:
        value = re.sub(r'^(?:o|a) ', '', value)
    names = []
    for part in value.split(','):
        part = part.strip(' .!')
        if not part:
            continue
        if re.fullmatch(r'[a-z](?:[\s\-–—]+[a-z]){2,39}', part):
            names.append(re.sub(r'[\s\-–—]+', '', part))
        elif (re.fullmatch(r"[^\W\d_]+(?:[-'][^\W\d_]+)*(?: [^\W\d_]+(?:[-'][^\W\d_]+)*){0,3}", part)
              and (prefix or ' ' not in part)):
            names.append(part)
        else:
            return None
    if (names and len(set(names)) == 1
            and names[0] not in ('yes','no','correct','right','sim','isso','correto','exatamente','sou eu','pode confirmar')):
        return names[0]
    return None
