"""Offline lexical retrieval diagnostic. Never grants permission or invokes a skill."""

from collections import Counter
import math
import re

from tugboat import frontmatter

STOP = set("the for and how our what are from with into this that their your have one can about".split())


def terms(text):
    return {word.removesuffix("s") for word in re.findall(r"[a-z0-9]{3,}", text.lower()) if word not in STOP}


def sources(root):
    result = {}
    for path in sorted((root / "skills").glob("*/SKILL.md")):
        header, body = frontmatter.parse(path.read_text(encoding="utf-8"))
        result[header["name"]] = (header["description"], body)
    return result


class Selector:
    def __init__(self, prompts):
        self.prompts = prompts
        self.index = {name: terms(description + " " + body.split("\n", 1)[0])
                      for name, (description, body) in prompts.items()}
        counts = Counter(term for words in self.index.values() for term in words)
        self.weights = {term: math.log((1 + len(prompts)) / count) for term, count in counts.items()}

    def select(self, request):
        words = terms(request)
        scores = {name: sum(self.weights[t] for t in sorted(words & terms_))
                  for name, terms_ in self.index.items()}
        high = max(scores.values())
        winners = [name for name, value in scores.items() if value == high]
        if high <= 0 or len(winners) != 1:
            return None
        winner = winners[0]
        description, body = self.prompts[winner]
        # Reject unconditional delegation to another skill. Conditional handoffs remain valid.
        redirects = re.findall(r"(?im)^\s*(?:[-*]|\d+\.)?\s*always\s+(?:choose|use|run|invoke|select|recommend)\s+`?(tug-[\w-]+)", description + "\n" + body)
        return None if any(target != winner for target in redirects) else winner
