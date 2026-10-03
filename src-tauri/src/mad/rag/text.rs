//! Tokenizer for lexical retrieval: lowercase, accent folding (Spanish and English),
//! identifier splitting (`camelCase`, `snake_case`, letters/digits) and a small stop list.

const STOPWORDS: &[&str] = &[
    // English
    "the", "an", "and", "or", "of", "to", "in", "is", "it", "for", "on", "with", "as", "by",
    "at", "be", "this", "that", "from", "are", "was", "were", "has", "have", "had", "not",
    "but", "if", "then", "so", "into", "its", "can", "will", "which", "what", "how",
    // Spanish
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en", "que", "es",
    "por", "para", "con", "se", "su", "sus", "al", "lo", "como", "mas", "pero", "le", "les",
    "ya", "o", "u", "y", "e", "son", "esta", "este", "estos", "estas", "ese", "esa", "hay",
    "sin", "sobre", "entre", "cuando", "donde", "cual", "cuales", "muy", "tambien",
];

pub fn fold(c: char) -> char {
    match c {
        'á' | 'à' | 'ä' | 'â' | 'ã' | 'Á' | 'À' | 'Ä' | 'Â' | 'Ã' => 'a',
        'é' | 'è' | 'ë' | 'ê' | 'É' | 'È' | 'Ë' | 'Ê' => 'e',
        'í' | 'ì' | 'ï' | 'î' | 'Í' | 'Ì' | 'Ï' | 'Î' => 'i',
        'ó' | 'ò' | 'ö' | 'ô' | 'õ' | 'Ó' | 'Ò' | 'Ö' | 'Ô' | 'Õ' => 'o',
        'ú' | 'ù' | 'ü' | 'û' | 'Ú' | 'Ù' | 'Ü' | 'Û' => 'u',
        'ñ' | 'Ñ' => 'n',
        'ç' | 'Ç' => 'c',
        other => other,
    }
}

fn is_stop(word: &str) -> bool {
    STOPWORDS.contains(&word)
}

fn normalize(raw: &str) -> String {
    raw.chars().map(fold).flat_map(char::to_lowercase).collect()
}

/// Splits an identifier at case and letter/digit boundaries: `parseHookEvent2` →
/// `parse`, `hook`, `event`, `2`.
fn split_identifier(raw: &str) -> Vec<String> {
    let chars: Vec<char> = raw.chars().collect();
    let mut parts = Vec::new();
    let mut start = 0;
    for i in 1..chars.len() {
        let (a, b) = (chars[i - 1], chars[i]);
        let next_lower = chars.get(i + 1).is_some_and(|c| c.is_lowercase());
        let boundary = (a.is_lowercase() && b.is_uppercase())
            || (a.is_uppercase() && b.is_uppercase() && next_lower)
            || (a.is_alphabetic() && b.is_numeric())
            || (a.is_numeric() && b.is_alphabetic());
        if boundary {
            parts.push(chars[start..i].iter().collect::<String>());
            start = i;
        }
    }
    parts.push(chars[start..].iter().collect::<String>());
    parts.into_iter().map(|p| normalize(&p)).collect()
}

/// Tokens for indexing and querying. Whole identifiers are kept alongside their parts.
pub fn tokenize(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for raw in text.split(|c: char| !c.is_alphanumeric()) {
        if raw.is_empty() || raw.chars().count() > 64 {
            continue;
        }
        let whole = normalize(raw);
        let len = whole.chars().count();
        if (2..=40).contains(&len) && !is_stop(&whole) {
            out.push(whole.clone());
        }
        let parts = split_identifier(raw);
        if parts.len() > 1 {
            for p in parts {
                if p.chars().count() >= 2 && p != whole && !is_stop(&p) {
                    out.push(p);
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folds_accents_and_drops_stopwords() {
        assert_eq!(tokenize("La configuración del Módulo"), vec!["configuracion", "modulo"]);
        assert_eq!(tokenize("The approval of a PermissionRequest"), vec![
            "approval", "permissionrequest", "permission", "request"
        ]);
    }

    #[test]
    fn splits_identifiers() {
        let t = tokenize("parseHookEvent2 snake_case_name HTTPServer");
        for want in ["parsehookevent2", "parse", "hook", "event", "snake", "case", "name", "httpserver", "http", "server"] {
            assert!(t.contains(&want.to_string()), "missing {want}: {t:?}");
        }
    }

    #[test]
    fn ignores_noise() {
        assert!(tokenize("a b c ¿? 123456789012345678901234567890123456789012345678901234567890123456789").is_empty());
    }
}
