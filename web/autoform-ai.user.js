// ==UserScript==
// @name         AutoForm AI — Self-Learning Workday & Form Filler (Mobile + Sync)
// @namespace    https://github.com/ananta/autoform-ai
// @version      1.0.0
// @description  Learns answers as you fill any form (including Workday), auto-fills future forms, and syncs via Job Hunter cloud memory.
// @match        *://*/*
// @run-at       document-idle
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @connect      *
// ==/UserScript==

(function () {
  'use strict';

  if (window.__AUTOFORM_USERSCRIPT_LOADED__) return;
  window.__AUTOFORM_USERSCRIPT_LOADED__ = true;

(function (root) {
  'use strict';

  const STOP_WORDS = new Set([
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'do', 'does', 'did', 'have', 'has', 'had', 'will', 'would', 'shall',
    'should', 'can', 'could', 'may', 'might', 'must', 'of', 'in', 'to',
    'for', 'with', 'on', 'at', 'from', 'by', 'as', 'or', 'and', 'if',
    'this', 'that', 'these', 'those', 'your', 'you', 'please', 'enter',
    'select', 'choose', 'provide', 'type', 'required', 'optional'
  ]);

  const SYNONYMS = {
    fname: 'first',
    firstname: 'first name',
    givenname: 'first name',
    lname: 'last',
    lastname: 'last name',
    surname: 'last name',
    familyname: 'last name',
    mail: 'email',
    tel: 'phone',
    telephone: 'phone',
    mobile: 'phone',
    cell: 'phone',
    zip: 'postal',
    zipcode: 'postal code',
    postcode: 'postal code',
    province: 'state',
    region: 'state',
    apt: 'line 2',
    suite: 'line 2',
    uni: 'university',
    college: 'university',
    school: 'university',
    employer: 'company',
    org: 'organization',
    compensation: 'salary',
    pay: 'salary',
    visa: 'sponsorship',
    citizenship: 'authorized',
    eligible: 'authorized'
  };

  // Canonical field definitions with Workday automation-id hints & positive/negative patterns
  const CANONICAL_FIELDS = [
    {
      key: 'firstName',
      label: 'First Name',
      category: 'Personal',
      automationIds: ['legalNameSection_firstName', 'firstName', 'preferredNameSection_firstName'],
      autocomplete: ['given-name'],
      patterns: [/\bfirst\s*name\b/i, /\bgiven\s*name\b/i, /\bfname\b/i],
      negative: [/emergency|reference|supervisor|manager|contact|preferred|middle|last|company/i]
    },
    {
      key: 'middleName',
      label: 'Middle Name',
      category: 'Personal',
      automationIds: ['legalNameSection_middleName', 'middleName'],
      autocomplete: ['additional-name'],
      patterns: [/\bmiddle\s*name\b/i, /\bmiddle\s*initial\b/i, /\bmname\b/i],
      negative: [/emergency|reference/i]
    },
    {
      key: 'lastName',
      label: 'Last Name',
      category: 'Personal',
      automationIds: ['legalNameSection_lastName', 'lastName'],
      autocomplete: ['family-name'],
      patterns: [/\blast\s*name\b/i, /\bfamily\s*name\b/i, /\bsurname\b/i, /\blname\b/i],
      negative: [/emergency|reference|supervisor|manager|contact|first|middle|company/i]
    },
    {
      key: 'preferredName',
      label: 'Preferred Name',
      category: 'Personal',
      automationIds: ['preferredName', 'preferredFirstName'],
      autocomplete: ['nickname'],
      patterns: [/\bpreferred\s*(first\s*)?name\b/i, /\bnickname\b/i],
      negative: []
    },
    {
      key: 'fullName',
      label: 'Full Name',
      category: 'Personal',
      automationIds: ['fullName'],
      autocomplete: ['name'],
      patterns: [/\bfull\s*name\b/i, /\byour\s*name\b/i, /\bapplicant\s*name\b/i, /^\s*name\s*\*?\s*$/i],
      negative: [/company|school|university|college|employer|project|user|first|last|middle|preferred|emergency|reference|supervisor|file|document/i]
    },
    {
      key: 'email',
      label: 'Email Address',
      category: 'Personal',
      automationIds: ['email', 'emailAddress'],
      autocomplete: ['email'],
      patterns: [/\be-?mail(\s*address)?\b/i],
      negative: [/confirm|verify|retype|emergency|reference|supervisor|manager/i]
    },
    {
      key: 'phoneType',
      label: 'Phone Device Type',
      category: 'Personal',
      automationIds: ['phone-device-type', 'phoneDeviceType'],
      autocomplete: [],
      patterns: [/\bphone\s*(device\s*)?type\b/i, /\bdevice\s*type\b/i],
      negative: []
    },
    {
      key: 'phoneCountryCode',
      label: 'Country Phone Code',
      category: 'Personal',
      automationIds: ['country-phone-code', 'phoneCountryCode'],
      autocomplete: ['tel-country-code'],
      patterns: [/\bcountry\s*phone\s*code\b/i, /\bdial(ing)?\s*code\b/i],
      negative: []
    },
    {
      key: 'phone',
      label: 'Phone Number',
      category: 'Personal',
      automationIds: ['phone-number', 'phoneNumber', 'phone'],
      autocomplete: ['tel', 'tel-national'],
      patterns: [/\bphone(\s*number)?\b/i, /\bmobile(\s*number)?\b/i, /\bcell(\s*phone)?\b/i, /\btelephone\b/i],
      negative: [/type|device|extension|ext\b|country\s*phone\s*code|emergency|reference|supervisor|fax/i]
    },
    {
      key: 'addressLine1',
      label: 'Address Line 1',
      category: 'Address',
      automationIds: ['addressSection_addressLine1', 'addressLine1', 'streetAddress'],
      autocomplete: ['address-line1', 'street-address'],
      patterns: [/\baddress(\s*line)?\s*1\b/i, /\bstreet\s*address\b/i, /^\s*address\s*\*?\s*$/i],
      negative: [/email|ip|web|url|mac|line\s*2|company|employer/i]
    },
    {
      key: 'addressLine2',
      label: 'Address Line 2',
      category: 'Address',
      automationIds: ['addressSection_addressLine2', 'addressLine2'],
      autocomplete: ['address-line2'],
      patterns: [/\baddress(\s*line)?\s*2\b/i, /\bapt\b/i, /\bsuite\b/i, /\bapartment\b/i],
      negative: []
    },
    {
      key: 'city',
      label: 'City',
      category: 'Address',
      automationIds: ['addressSection_city', 'city'],
      autocomplete: ['address-level2'],
      patterns: [/\bcity\b/i, /\btown\b/i, /\blocality\b/i],
      negative: [/company|school|university|work\s*location/i]
    },
    {
      key: 'state',
      label: 'State / Province',
      category: 'Address',
      automationIds: ['addressSection_countryRegion', 'addressSection_state', 'state', 'countryRegion'],
      autocomplete: ['address-level1'],
      patterns: [/\bstate\b/i, /\bprovince\b/i, /\bstate\s*\/\s*province\b/i, /\bregion\b/i],
      negative: [/country|united\s*states|statement|visa|veteran|disability/i]
    },
    {
      key: 'postalCode',
      label: 'Postal / ZIP Code',
      category: 'Address',
      automationIds: ['addressSection_postalCode', 'postalCode', 'zipCode'],
      autocomplete: ['postal-code'],
      patterns: [/\bpostal\s*code\b/i, /\bzip(\s*code)?\b/i, /\bpostcode\b/i],
      negative: []
    },
    {
      key: 'country',
      label: 'Country',
      category: 'Address',
      automationIds: ['addressSection_country', 'country'],
      autocomplete: ['country', 'country-name'],
      patterns: [/^\s*country(\s*\/\s*territory)?\s*\*?\s*$/i, /\bcountry\s*of\s*residence\b/i],
      negative: [/phone\s*code|region|state|province|citizenship/i]
    },
    {
      key: 'linkedin',
      label: 'LinkedIn URL',
      category: 'Links',
      automationIds: ['linkedinQuestion', 'linkedin'],
      autocomplete: [],
      patterns: [/\blinkedin\b/i],
      negative: []
    },
    {
      key: 'github',
      label: 'GitHub URL',
      category: 'Links',
      automationIds: ['github'],
      autocomplete: [],
      patterns: [/\bgithub\b/i],
      negative: []
    },
    {
      key: 'portfolio',
      label: 'Website / Portfolio',
      category: 'Links',
      automationIds: ['website', 'portfolio'],
      autocomplete: ['url'],
      patterns: [/\bportfolio\b/i, /\bpersonal\s*website\b/i, /\bwebsite(\s*url)?\b/i],
      negative: [/company\s*website/i]
    },
    {
      key: 'howDidYouHear',
      label: 'How Did You Hear About Us',
      category: 'Application',
      automationIds: ['sourceSection', 'howDidYouHearAboutUs', 'source'],
      autocomplete: [],
      patterns: [/how\s*did\s*you\s*hear/i, /\breferral\s*source\b/i, /\bsource\b/i],
      negative: [/open\s*source/i]
    },
    {
      key: 'previouslyWorked',
      label: 'Previously Worked Here',
      category: 'Application',
      automationIds: ['previousWorker', 'previouslyWorked'],
      autocomplete: [],
      patterns: [/previously\s*(worked|employed)/i, /worked\s*(for|at|with).*(before|previously)/i, /former\s*employee/i],
      negative: []
    },
    {
      key: 'workAuthorized',
      label: 'Work Authorization',
      category: 'Work Auth',
      automationIds: ['workAuthorization'],
      autocomplete: [],
      patterns: [/legally\s*authorized\s*to\s*work/i, /authorized\s*to\s*work/i, /eligible\s*to\s*work/i, /work\s*authorization/i],
      negative: [/sponsorship|visa/i]
    },
    {
      key: 'requireSponsorship',
      label: 'Visa Sponsorship Required',
      category: 'Work Auth',
      automationIds: ['sponsorship'],
      autocomplete: [],
      patterns: [/require\s*(visa\s*)?sponsorship/i, /need\s*(visa\s*)?sponsorship/i, /sponsorship\s*for\s*employment/i, /immigration\s*sponsorship/i],
      negative: []
    },
    {
      key: 'over18',
      label: '18 Years or Older',
      category: 'Application',
      automationIds: [],
      autocomplete: [],
      patterns: [/at\s*least\s*18/i, /18\s*years\s*(of\s*age|or\s*older)/i, /legal\s*working\s*age/i],
      negative: []
    },
    {
      key: 'relocate',
      label: 'Willing to Relocate',
      category: 'Application',
      automationIds: [],
      patterns: [/willing\s*to\s*relocate/i, /open\s*to\s*relocation/i, /\brelocate\b/i],
      autocomplete: [],
      negative: []
    },
    {
      key: 'desiredSalary',
      label: 'Desired Salary',
      category: 'Application',
      automationIds: [],
      autocomplete: [],
      patterns: [/(desired|expected|target)\s*(base\s*)?(salary|compensation|pay)/i, /\bsalary\s*expectation/i],
      negative: []
    },
    {
      key: 'school',
      label: 'School / University',
      category: 'Education',
      automationIds: ['school', 'schoolName'],
      autocomplete: [],
      patterns: [/\bschool(\s*name)?\b/i, /\buniversity\b/i, /\bcollege\b/i, /\binstitution\b/i],
      negative: [/high\s*school/i]
    },
    {
      key: 'degree',
      label: 'Degree',
      category: 'Education',
      automationIds: ['degree'],
      autocomplete: [],
      patterns: [/\bdegree\b/i, /\beducation\s*level\b/i],
      negative: []
    },
    {
      key: 'major',
      label: 'Field of Study / Major',
      category: 'Education',
      automationIds: ['fieldOfStudy', 'major'],
      autocomplete: [],
      patterns: [/\bfield\s*of\s*study\b/i, /\bmajor\b/i, /\barea\s*of\s*study\b/i],
      negative: []
    },
    {
      key: 'gpa',
      label: 'GPA',
      category: 'Education',
      automationIds: ['gpa'],
      autocomplete: [],
      patterns: [/\bgpa\b/i, /\bgrade\s*point\b/i],
      negative: []
    },
    {
      key: 'jobTitle',
      label: 'Current / Recent Job Title',
      category: 'Experience',
      automationIds: ['jobTitle'],
      autocomplete: ['organization-title'],
      patterns: [/\bjob\s*title\b/i, /\bposition\s*title\b/i, /\bcurrent\s*title\b/i],
      negative: [/prefix|salutation|mr|mrs/i]
    },
    {
      key: 'company',
      label: 'Current / Recent Company',
      category: 'Experience',
      automationIds: ['company', 'companyName', 'employer'],
      autocomplete: ['organization'],
      patterns: [/\bcompany(\s*name)?\b/i, /\bemployer(\s*name)?\b/i, /\borganization\b/i],
      negative: [/previously|worked\s*for/i]
    },
    {
      key: 'gender',
      label: 'Gender (EEO)',
      category: 'EEO',
      automationIds: ['gender'],
      autocomplete: [],
      patterns: [/\bgender\b/i, /\bsex\b/i],
      negative: []
    },
    {
      key: 'ethnicity',
      label: 'Race / Ethnicity (EEO)',
      category: 'EEO',
      automationIds: ['ethnicity', 'hispanicOrLatino', 'race'],
      autocomplete: [],
      patterns: [/\bethnicity\b/i, /\brace\b/i, /\bhispanic\b/i],
      negative: [/grace|trace|track/i]
    },
    {
      key: 'veteranStatus',
      label: 'Veteran Status (EEO)',
      category: 'EEO',
      automationIds: ['veteranStatus'],
      autocomplete: [],
      patterns: [/\bveteran\b/i, /\bprotected\s*veteran\b/i],
      negative: []
    },
    {
      key: 'disabilityStatus',
      label: 'Disability Status (EEO)',
      category: 'EEO',
      automationIds: ['disabilityStatus'],
      autocomplete: [],
      patterns: [/\bdisability\b/i, /\bdisabled\b/i],
      negative: []
    }
  ];

  const SENSITIVE_PATTERNS = [
    /password/i,
    /passcode/i,
    /\bpin\b/i,
    /\bcvv\b|\bcvc\b|\bsecurity\s*code\b/i,
    /credit\s*card|card\s*number|cc-number|cc-exp|cc-csc/i,
    /\bssn\b|social\s*security/i,
    /\bpassport\b/i,
    /\btax\s*id\b|\bein\b|\btin\b/i,
    /\bsecret\b|\btoken\b|\bapi\s*key\b/i,
    /one-time-code|\botp\b|verification\s*code|captcha/i,
    /confirm\s*(password|email)/i
  ];

  function normalizeText(text) {
    if (!text) return '';
    return String(text)
      .toLowerCase()
      .replace(/[*•:?!()[\]{}]/g, ' ')
      .replace(/[_-]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function tokenize(text) {
    const norm = normalizeText(text);
    if (!norm) return [];
    const expanded = [];
    for (const raw of norm.split(' ')) {
      if (!raw || raw.length < 2) continue;
      const mapped = SYNONYMS[raw] || raw;
      for (const part of mapped.split(' ')) {
        if (part && !STOP_WORDS.has(part)) {
          expanded.push(part);
        }
      }
    }
    return Array.from(new Set(expanded));
  }

  function isSensitiveField(descriptor) {
    const type = (descriptor.type || '').toLowerCase();
    const tag = (descriptor.tag || '').toLowerCase();
    if (type === 'password' || type === 'hidden' || type === 'file') {
      return true;
    }
    if (tag === 'input' && (type === 'submit' || type === 'button' || type === 'reset' || type === 'image')) {
      return true;
    }
    const ac = (descriptor.autocomplete || '').toLowerCase();
    if (ac.includes('password') || ac.startsWith('cc-') || ac === 'one-time-code') {
      return true;
    }
    const combined = [
      descriptor.label,
      descriptor.question,
      descriptor.name,
      descriptor.id,
      descriptor.placeholder,
      descriptor.automationId
    ].filter(Boolean).join(' ');

    return SENSITIVE_PATTERNS.some((re) => re.test(combined));
  }

  function classifyCanonicalField(descriptor) {
    const automationId = (descriptor.automationId || '').trim();
    const ac = (descriptor.autocomplete || '').toLowerCase().trim();
    const textCandidates = [
      descriptor.label,
      descriptor.question,
      descriptor.ariaLabel,
      descriptor.placeholder,
      descriptor.name,
      descriptor.id
    ].filter(Boolean);
    const fullText = textCandidates.join(' ');

    // 1. Check exact / suffix Workday data-automation-id match first
    if (automationId) {
      for (const def of CANONICAL_FIELDS) {
        if (def.automationIds.some((aid) => automationId === aid || automationId.endsWith('_' + aid) || automationId.endsWith('-' + aid))) {
          if (!def.negative.some((neg) => neg.test(fullText))) {
            return def.key;
          }
        }
      }
    }

    // 2. Check HTML autocomplete attribute
    if (ac) {
      for (const def of CANONICAL_FIELDS) {
        if (def.autocomplete.includes(ac)) {
          return def.key;
        }
      }
    }

    // 3. Check primary label / question / placeholder patterns
    const primaryText = [descriptor.label, descriptor.question, descriptor.ariaLabel, descriptor.placeholder]
      .filter(Boolean)
      .join(' ');
    const fallbackText = [descriptor.name, descriptor.id].filter(Boolean).join(' ').replace(/[_-]+/g, ' ');
    const targetText = primaryText || fallbackText;

    if (!targetText) return null;

    for (const def of CANONICAL_FIELDS) {
      if (def.negative.some((neg) => neg.test(targetText))) continue;
      if (def.patterns.some((re) => re.test(targetText))) {
        return def.key;
      }
    }

    return null;
  }

  function buildSignature(descriptor) {
    const label = normalizeText(descriptor.question || descriptor.label || descriptor.ariaLabel || descriptor.placeholder || descriptor.name || descriptor.id || descriptor.automationId);
    const section = descriptor.sectionKey ? `${descriptor.sectionKey}:${descriptor.sectionIndex || 0}` : '';
    return {
      canonicalKey: classifyCanonicalField(descriptor),
      normalizedLabel: label,
      tokens: tokenize(label),
      automationId: (descriptor.automationId || '').trim(),
      fieldKind: descriptor.fieldKind || 'text', // text, select, radio, checkbox, combobox
      section
    };
  }

  function jaccardSimilarity(tokensA, tokensB) {
    if (!tokensA.length || !tokensB.length) return 0;
    const setA = new Set(tokensA);
    const setB = new Set(tokensB);
    let intersection = 0;
    for (const t of setA) {
      if (setB.has(t)) intersection++;
    }
    const union = setA.size + setB.size - intersection;
    return union === 0 ? 0 : intersection / union;
  }

  function scoreMatch(targetSig, targetDesc, learnedEntry) {
    // Section compatibility: if either is inside a numbered repeater (e.g. workExperience:1), require matching index or non-repeater
    if (targetSig.section && learnedEntry.section && targetSig.section !== learnedEntry.section) {
      return 0;
    }

    let score = 0;

    // Exact Workday data-automation-id match
    if (targetSig.automationId && learnedEntry.automationId && targetSig.automationId === learnedEntry.automationId) {
      score = Math.max(score, 0.96);
    }

    // Exact normalized label match
    if (targetSig.normalizedLabel && learnedEntry.normalizedLabel && targetSig.normalizedLabel === learnedEntry.normalizedLabel) {
      score = Math.max(score, 0.95);
    }

    // Canonical key match (only when section doesn't conflict)
    if (targetSig.canonicalKey && learnedEntry.canonicalKey && targetSig.canonicalKey === learnedEntry.canonicalKey) {
      score = Math.max(score, 0.90);
    }

    // Token similarity for arbitrary questions ("Are you authorized...", "Do you have a clearance...")
    if (targetSig.tokens.length && learnedEntry.tokens && learnedEntry.tokens.length) {
      const sim = jaccardSimilarity(targetSig.tokens, learnedEntry.tokens);
      if (sim >= 0.55) {
        score = Math.max(score, 0.60 + sim * 0.34);
      }
    }

    // Slight domain affinity bonus if learned on the same site/domain
    if (score > 0.5 && targetDesc.domain && learnedEntry.domain && targetDesc.domain === learnedEntry.domain) {
      score = Math.min(1.0, score + 0.04);
    }

    return score;
  }

  /**
   * Finds the best value for a DOM field from learnedFields + structured profile.
   * Returns { value, source, confidence, canonicalKey, entryId } or null.
   */
  function findBestMatch(descriptor, profile, learnedFields) {
    if (isSensitiveField(descriptor)) return null;

    const sig = buildSignature(descriptor);

    // 1. Check learned field memories first (more specific, includes exact Q&A, domain affinity, repeater sections)
    let bestLearned = null;
    let bestScore = 0;

    if (Array.isArray(learnedFields)) {
      for (const entry of learnedFields) {
        if (entry.value === undefined || entry.value === null || entry.value === '') continue;
        const s = scoreMatch(sig, descriptor, entry);
        if (s > bestScore) {
          bestScore = s;
          bestLearned = entry;
        }
      }
    }

    if (bestLearned && bestScore >= 0.78) {
      return {
        value: bestLearned.value,
        source: 'learned',
        confidence: bestScore,
        canonicalKey: sig.canonicalKey || bestLearned.canonicalKey || null,
        entryId: bestLearned.id,
        matchedLabel: bestLearned.label
      };
    }

    // 2. Fallback to structured user profile by canonicalKey (unless it's a 2nd+ repeater item!)
    const repeaterIdx = descriptor.sectionIndex || 0;
    if (sig.canonicalKey && profile && repeaterIdx === 0) {
      const profileVal = profile[sig.canonicalKey];
      if (profileVal !== undefined && profileVal !== null && String(profileVal).trim() !== '') {
        return {
          value: profileVal,
          source: 'profile',
          confidence: 0.92,
          canonicalKey: sig.canonicalKey,
          entryId: null,
          matchedLabel: sig.canonicalKey
        };
      }
    }

    // 3. Lower-confidence learned match (still solid >= 0.72)
    if (bestLearned && bestScore >= 0.72) {
      return {
        value: bestLearned.value,
        source: 'learned',
        confidence: bestScore,
        canonicalKey: sig.canonicalKey || bestLearned.canonicalKey || null,
        entryId: bestLearned.id,
        matchedLabel: bestLearned.label
      };
    }

    return null;
  }

  /**
   * Smart boolean/option matcher for checkboxes, radios, select, and Workday dropdown options.
   */
  function matchOptionText(targetValue, optionTexts) {
    if (targetValue === undefined || targetValue === null) return -1;
    const targetNorm = normalizeText(String(targetValue));
    if (!targetNorm) return -1;

    const norms = optionTexts.map((t) => normalizeText(t));

    // 1. Exact normalized match
    const exactIdx = norms.findIndex((n) => n === targetNorm);
    if (exactIdx !== -1) return exactIdx;

    // 2. Boolean / Yes-No equivalence
    const yesWords = new Set(['yes', 'true', 'i am', 'agree', 'authorized', 'y']);
    const noWords = new Set(['no', 'false', 'i am not', 'decline', 'do not', 'n']);
    if (yesWords.has(targetNorm)) {
      const idx = norms.findIndex((n) => n === 'yes' || n.startsWith('yes ') || n.startsWith('i am ') || n === 'true');
      if (idx !== -1) return idx;
    }
    if (noWords.has(targetNorm)) {
      const idx = norms.findIndex((n) => n === 'no' || n.startsWith('no ') || n.startsWith('i am not') || n === 'false');
      if (idx !== -1) return idx;
    }

    // 3. US State / Country common abbreviations
    const ABBR = {
      us: 'united states',
      usa: 'united states of america',
      uk: 'united kingdom',
      ca: 'california',
      ny: 'new york',
      tx: 'texas',
      wa: 'washington',
      il: 'illinois',
      ma: 'massachusetts',
      nj: 'new jersey',
      fl: 'florida',
      ga: 'georgia',
      va: 'virginia',
      nc: 'north carolina',
      pa: 'pennsylvania',
      oh: 'ohio',
      mi: 'michigan',
      co: 'colorado',
      az: 'arizona',
      or: 'oregon'
    };
    const expanded = ABBR[targetNorm];
    if (expanded) {
      const abbrIdx = norms.findIndex((n) => n === expanded || n.includes(expanded));
      if (abbrIdx !== -1) return abbrIdx;
    }

    // 4. Substring containment (prefer shortest matching option to avoid overly broad matches)
    let bestIdx = -1;
    let bestLen = Infinity;
    for (let i = 0; i < norms.length; i++) {
      const n = norms[i];
      if (!n) continue;
      if (n.includes(targetNorm) || targetNorm.includes(n)) {
        if (n.length < bestLen) {
          bestLen = n.length;
          bestIdx = i;
        }
      }
    }
    if (bestIdx !== -1) return bestIdx;

    // 5. Token overlap fallback
    const tTokens = tokenize(targetNorm);
    let topSim = 0;
    let topIdx = -1;
    for (let i = 0; i < norms.length; i++) {
      const oTokens = tokenize(norms[i]);
      const sim = jaccardSimilarity(tTokens, oTokens);
      if (sim > topSim && sim >= 0.5) {
        topSim = sim;
        topIdx = i;
      }
    }
    return topIdx;
  }

  const api = {
    CANONICAL_FIELDS,
    normalizeText,
    tokenize,
    isSensitiveField,
    classifyCanonicalField,
    buildSignature,
    scoreMatch,
    findBestMatch,
    matchOptionText
  };

  root.AutoFormMatcher = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);

(function (root) {
  'use strict';

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.type === 'hidden') return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
  }

  function cleanLabelText(text) {
    if (!text) return '';
    return String(text)
      .replace(/\s+/g, ' ')
      .replace(/^\*+|\*+$/g, '')
      .replace(/\brequired\b/gi, '')
      .trim();
  }

  /**
   * Finds repeater section info (e.g. Workday workExperience-1 / education-2)
   */
  function detectRepeaterSection(el) {
    let cur = el;
    while (cur && cur !== document.body) {
      const aid = cur.getAttribute ? cur.getAttribute('data-automation-id') || '' : '';
      // Workday uses data-automation-id="workExperience-1", "education-2", etc.
      const wdMatch = aid.match(/^(workExperience|education|language|certification|skill|license)[-_](\d+)$/i);
      if (wdMatch) {
        return {
          sectionKey: wdMatch[1].toLowerCase(),
          sectionIndex: Math.max(0, parseInt(wdMatch[2], 10) - 1)
        };
      }
      // Generic repeater heading like "Work Experience 2", "Education #2"
      const heading = cur.querySelector ? cur.querySelector(':scope > h2, :scope > h3, :scope > h4, :scope > legend') : null;
      if (heading) {
        const hText = cleanLabelText(heading.textContent);
        const genMatch = hText.match(/^(work\s*experience|experience|education|employment)\s*#?\s*(\d+)$/i);
        if (genMatch) {
          return {
            sectionKey: genMatch[1].toLowerCase().replace(/\s+/g, ''),
            sectionIndex: Math.max(0, parseInt(genMatch[2], 10) - 1)
          };
        }
      }
      cur = cur.parentElement;
    }
    return { sectionKey: '', sectionIndex: 0 };
  }

  /**
   * Extracts rich descriptor metadata for a DOM control.
   */
  function getFieldDescriptor(el) {
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const automationId = el.getAttribute('data-automation-id') || '';
    const uxiType = el.getAttribute('data-uxi-widget-type') || '';

    let fieldKind = 'text';
    if (tag === 'select') fieldKind = 'select';
    else if (tag === 'textarea') fieldKind = 'textarea';
    else if (type === 'checkbox' || role === 'checkbox') fieldKind = 'checkbox';
    else if (type === 'radio' || role === 'radio' || role === 'radiogroup') fieldKind = 'radio';
    else if (
      el.getAttribute('aria-haspopup') === 'listbox' ||
      role === 'combobox' ||
      uxiType === 'selectinput'
    ) {
      fieldKind = 'combobox';
    }

    // Resolve label text from multiple standard + ARIA + Workday sources
    let label = '';
    let question = '';

    // 1. aria-labelledby
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy
        .split(/\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((node) => cleanLabelText(node.textContent));
      if (parts.length) label = parts.join(' ');
    }

    // 2. <label for="id">
    if (!label && el.id) {
      try {
        const forLabel = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (forLabel) label = cleanLabelText(forLabel.textContent);
      } catch (_) {}
    }

    // 3. Ancestor <label>
    if (!label) {
      const parentLabel = el.closest('label');
      if (parentLabel) {
        const clone = parentLabel.cloneNode(true);
        clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
        label = cleanLabelText(clone.textContent);
      }
    }

    // 4. Workday formField container or fieldset legend or Google Forms question container
    const formFieldWrap = el.closest(
      '[data-automation-id^="formField-"], [data-fkit-id], fieldset, [role="listitem"], .form-group, .field, .question'
    );
    if (formFieldWrap) {
      const qNode = formFieldWrap.querySelector(
        'legend, label, [data-automation-id="formLabel"], [role="heading"], h3, h4, .label, .field-label'
      );
      if (qNode && !qNode.contains(el)) {
        question = cleanLabelText(qNode.textContent);
      } else if (formFieldWrap.tagName === 'FIELDSET') {
        const leg = formFieldWrap.querySelector('legend');
        if (leg) question = cleanLabelText(leg.textContent);
      }
    }

    // 5. Previous sibling label/text fallback
    if (!label && !question && el.previousElementSibling) {
      const prev = el.previousElementSibling;
      if (['LABEL', 'SPAN', 'DIV', 'P', 'H4', 'H5'].includes(prev.tagName) && prev.textContent.length < 180) {
        label = cleanLabelText(prev.textContent);
      }
    }

    const ariaLabel = cleanLabelText(el.getAttribute('aria-label') || '');
    if (!label && ariaLabel && ariaLabel.toLowerCase() !== 'select one') {
      label = ariaLabel;
    }
    if (!label && question) {
      label = question;
    }

    // Workday often puts automationId on wrapper div [data-automation-id="formField-..."]
    let effectiveAutomationId = automationId;
    if (!effectiveAutomationId && formFieldWrap) {
      const wrapAid = formFieldWrap.getAttribute('data-automation-id') || '';
      if (wrapAid.startsWith('formField-')) {
        effectiveAutomationId = wrapAid.slice('formField-'.length);
      } else if (wrapAid) {
        effectiveAutomationId = wrapAid;
      }
    }

    const { sectionKey, sectionIndex } = detectRepeaterSection(el);

    return {
      element: el,
      tag,
      type,
      role,
      fieldKind,
      label,
      question: question || label,
      ariaLabel,
      placeholder: cleanLabelText(el.getAttribute('placeholder') || ''),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      automationId: effectiveAutomationId,
      uxiType,
      sectionKey,
      sectionIndex,
      domain: window.location.hostname
    };
  }

  /**
   * React/Vue/Angular-safe value setter
   */
  function setNativeValue(el, value) {
    const strVal = String(value);
    const proto =
      el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : el instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;

    const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
    const tracker = el._valueTracker;
    if (tracker) {
      try {
        tracker.setValue('__autoform_prev__');
      } catch (_) {}
    }

    el.focus({ preventScroll: true });
    if (descriptor && descriptor.set) {
      descriptor.set.call(el, strVal);
    } else {
      el.value = strVal;
    }

    el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
    el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
    el.dispatchEvent(new FocusEvent('blur', { bubbles: true }));
  }

  /**
   * Checks if a field is already filled (to respect fillEmptyOnly setting)
   */
  function isFieldFilled(el, descriptor) {
    if (descriptor.fieldKind === 'checkbox') {
      return el.checked || el.getAttribute('aria-checked') === 'true';
    }
    if (descriptor.fieldKind === 'radio') {
      if (descriptor.role === 'radiogroup') {
        return !!el.querySelector('[aria-checked="true"], input[type="radio"]:checked');
      }
      const name = el.getAttribute('name');
      if (name) {
        return !!document.querySelector(`input[type="radio"][name="${CSS.escape(name)}"]:checked`);
      }
      return el.checked;
    }
    if (descriptor.fieldKind === 'combobox') {
      if (descriptor.tag === 'input') {
        // Workday multiselect/typeahead puts selected pills inside parent container
        const pillWrap = el.closest('[data-uxi-widget-type="selectinput"], [data-automation-id="multiselectInputContainer"]');
        if (pillWrap && pillWrap.querySelector('[data-automation-id="selectedItem"], [data-automation-id="pill"]')) {
          return true;
        }
        return !!(el.value && el.value.trim());
      }
      const txt = cleanLabelText(el.textContent);
      return !!(txt && !/^(select\s*one|choose|select|--\s*select\s*--)$/i.test(txt));
    }
    if (descriptor.tag === 'select') {
      const opt = el.options[el.selectedIndex];
      return !!(el.value && opt && !/^(select|choose|--)/i.test(opt.textContent.trim()));
    }
    return !!(el.value && el.value.trim().length > 0);
  }

  /**
   * Waits for an open Workday/ARIA listbox popup to render options.
   */
  async function waitForListboxOptions(timeoutMs = 1500) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const listboxes = Array.from(
        document.querySelectorAll('[role="listbox"], [data-automation-id="activeListContainer"], ul[data-automation-id="menuList"]')
      ).filter(isVisible);

      for (const lb of listboxes) {
        const opts = Array.from(
          lb.querySelectorAll('[role="option"], [data-automation-id="promptOption"], [data-automation-id="menuItem"], li')
        ).filter((o) => isVisible(o) && cleanLabelText(o.textContent).length > 0);
        if (opts.length > 0) {
          return { listbox: lb, options: opts };
        }
      }
      await sleep(75);
    }
    return null;
  }

  /**
   * Fills a single DOM field (standard input, select, checkbox, radio group, or Workday combobox).
   */
  async function fillField(descriptor, targetValue, options = {}) {
    const Matcher = root.AutoFormMatcher;
    const el = descriptor.element;
    if (!el || !el.isConnected) return false;

    if (options.fillEmptyOnly && isFieldFilled(el, descriptor)) {
      return false;
    }

    // 1. Standard <select>
    if (descriptor.fieldKind === 'select') {
      const opts = Array.from(el.options);
      const idx = Matcher.matchOptionText(targetValue, opts.map((o) => o.textContent));
      if (idx !== -1 && opts[idx]) {
        setNativeValue(el, opts[idx].value);
        return true;
      }
      return false;
    }

    // 2. Checkbox
    if (descriptor.fieldKind === 'checkbox') {
      const norm = Matcher.normalizeText(String(targetValue));
      const shouldCheck = ['yes', 'true', '1', 'on', 'checked', 'agree'].includes(norm);
      const isChecked = descriptor.tag === 'input' ? el.checked : el.getAttribute('aria-checked') === 'true';
      if (shouldCheck !== isChecked) {
        el.click();
        return true;
      }
      return false;
    }

    // 3. Radio group (either [role="radiogroup"] or input[type="radio"] group)
    if (descriptor.fieldKind === 'radio') {
      let radios = [];
      if (descriptor.role === 'radiogroup') {
        radios = Array.from(el.querySelectorAll('[role="radio"], input[type="radio"]'));
      } else {
        const name = el.getAttribute('name');
        radios = name
          ? Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(name)}"]`))
          : [el];
      }
      const labels = radios.map((r) => getRadioOptionLabel(r));
      const idx = Matcher.matchOptionText(targetValue, labels);
      if (idx !== -1 && radios[idx]) {
        radios[idx].click();
        return true;
      }
      return false;
    }

    // 4. Workday / ARIA Combobox / Custom Dropdown
    if (descriptor.fieldKind === 'combobox') {
      // Typeahead input (Workday selectinput) vs button dropdown
      if (descriptor.tag === 'input') {
        setNativeValue(el, targetValue);
        el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
        await sleep(options.workdayDelayMs || 220);
        const found = await waitForListboxOptions(1200);
        if (found) {
          const idx = Matcher.matchOptionText(
            targetValue,
            found.options.map((o) => cleanLabelText(o.textContent))
          );
          if (idx !== -1) {
            found.options[idx].click();
            await sleep(80);
            return true;
          }
        }
        return true;
      }

      // Button dropdown: click to open listbox, pick matching option
      el.focus({ preventScroll: true });
      el.click();
      await sleep(options.workdayDelayMs || 180);
      const found = await waitForListboxOptions(1500);
      if (found) {
        const idx = Matcher.matchOptionText(
          targetValue,
          found.options.map((o) => cleanLabelText(o.textContent))
        );
        if (idx !== -1) {
          found.options[idx].click();
          await sleep(80);
          return true;
        }
        // Close popup if nothing matched so UI doesn't stay stuck open
        document.body.click();
      }
      return false;
    }

    // 5. Standard text / email / tel / url / number / date / textarea
    setNativeValue(el, targetValue);
    return true;
  }

  /**
   * Scans the current document for fillable fields, deduplicating radio groups.
   */
  function scanFormFields() {
    const Matcher = root.AutoFormMatcher;
    const selector = [
      'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="file"]):not([type="image"])',
      'textarea',
      'select',
      'button[aria-haspopup="listbox"]',
      '[role="combobox"]',
      '[role="radiogroup"]',
      '[role="checkbox"]'
    ].join(', ');

    const rawNodes = Array.from(document.querySelectorAll(selector));
    const descriptors = [];
    const seenRadioNames = new Set();
    const seenElements = new Set();

    for (const el of rawNodes) {
      if (!isVisible(el)) continue;
      if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.readOnly) continue;

      // Skip inputs nested inside an already-captured radiogroup
      const parentRadioGroup = el.closest('[role="radiogroup"]');
      if (parentRadioGroup && el !== parentRadioGroup) continue;

      // Skip native radio buttons after the first in the same group
      if (el.tagName === 'INPUT' && el.type === 'radio') {
        const rName = el.getAttribute('name');
        if (rName) {
          if (seenRadioNames.has(rName)) continue;
          seenRadioNames.add(rName);
        }
      }

      // Skip our own AutoForm floating HUD/UI if any
      if (el.closest('#autoform-ai-hud')) continue;

      if (seenElements.has(el)) continue;
      seenElements.add(el);

      const desc = getFieldDescriptor(el);
      if (Matcher.isSensitiveField(desc)) continue;
      if (!desc.label && !desc.question && !desc.automationId && !desc.name && !desc.id && !desc.placeholder) {
        continue;
      }

      descriptors.push(desc);
    }

    return descriptors;
  }

  /**
   * Extracts current value of a control for learning.
   */
  function extractValueForLearning(el, descriptor) {
    if (!el) return null;
    if (descriptor.fieldKind === 'select') {
      const opt = el.options[el.selectedIndex];
      if (!opt || !el.value) return null;
      const txt = cleanLabelText(opt.textContent);
      if (/^(select|choose|--)/i.test(txt)) return null;
      return txt || el.value;
    }
    if (descriptor.fieldKind === 'checkbox') {
      const checked = descriptor.tag === 'input' ? el.checked : el.getAttribute('aria-checked') === 'true';
      return checked ? 'Yes' : 'No';
    }
    if (descriptor.fieldKind === 'radio') {
      // el might be the clicked radio button itself
      return descriptor.radioChoiceLabel || cleanLabelText(el.value);
    }
    if (descriptor.fieldKind === 'combobox') {
      if (descriptor.tag === 'input') {
        return el.value ? el.value.trim() : null;
      }
      const txt = cleanLabelText(el.textContent);
      if (!txt || /^(select\s*one|choose|select|--\s*select\s*--)$/i.test(txt)) return null;
      return txt;
    }
    return el.value ? el.value.trim() : null;
  }

  /**
   * Extracts the choice label of an individual radio option without falling back to group question.
   */
  function getRadioOptionLabel(radioEl) {
    const aria = cleanLabelText(radioEl.getAttribute('aria-label') || '');
    if (aria) return aria;
    if (radioEl.id) {
      try {
        const forLbl = document.querySelector(`label[for="${CSS.escape(radioEl.id)}"]`);
        if (forLbl) return cleanLabelText(forLbl.textContent);
      } catch (_) {}
    }
    const parentLabel = radioEl.closest('label');
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
      const txt = cleanLabelText(clone.textContent);
      if (txt) return txt;
    }
    const ownText = cleanLabelText(radioEl.textContent || '');
    if (ownText) return ownText;
    return cleanLabelText(radioEl.value || '');
  }

  /**
   * Special descriptor builder when user clicks a specific radio option
   */
  function getRadioGroupDescriptor(radioEl) {
    const group = radioEl.closest('[role="radiogroup"], fieldset, [data-automation-id^="formField-"], [role="listitem"]');
    const choiceDesc = getFieldDescriptor(radioEl);
    const choiceLabel = getRadioOptionLabel(radioEl);

    let question = '';
    if (group) {
      const qNode = group.querySelector('legend, [data-automation-id="formLabel"], [role="heading"], h3, h4, label, .label');
      if (qNode && !qNode.contains(radioEl)) {
        question = cleanLabelText(qNode.textContent);
      }
    }
    if (!question) question = choiceDesc.question;

    return Object.assign({}, choiceDesc, {
      element: group || radioEl,
      fieldKind: 'radio',
      label: question || choiceDesc.name || 'Radio Question',
      question: question || choiceDesc.name || 'Radio Question',
      radioChoiceLabel: choiceLabel
    });
  }

  root.AutoFormDOM = {
    isVisible,
    cleanLabelText,
    getFieldDescriptor,
    getRadioGroupDescriptor,
    extractValueForLearning,
    scanFormFields,
    fillField,
    isFieldFilled,
    sleep
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);


  // ---------------- Cross-Browser Mobile Userscript Storage & Cloud Sync ----------------
  const STORE_KEY = 'autoform_ai_state_v1';
  const DEFAULT_SETTINGS = {
    autoLearn: true,
    autoFillOnLoad: false,
    showFloatingHud: true,
    fillEmptyOnly: true,
    workdayDelayMs: 220,
    syncUrl: '',
    syncPin: '',
    autoSync: true,
    lastSyncedAt: 0
  };

  function gmRead(key, fallback) {
    try {
      if (typeof GM_getValue === 'function') {
        const raw = GM_getValue(key, '');
        return raw ? JSON.parse(raw) : fallback;
      }
    } catch (_) {}
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function gmWrite(key, obj) {
    const serialized = JSON.stringify(obj);
    try {
      if (typeof GM_setValue === 'function') {
        GM_setValue(key, serialized);
        return;
      }
    } catch (_) {}
    try {
      localStorage.setItem(key, serialized);
    } catch (_) {}
  }

  function httpPostJson(url, headers, bodyObj) {
    return new Promise((resolve, reject) => {
      if (typeof GM_xmlhttpRequest === 'function') {
        GM_xmlhttpRequest({
          method: 'POST',
          url,
          headers,
          data: JSON.stringify(bodyObj),
          timeout: 15000,
          onload: (resp) => {
            if (resp.status >= 200 && resp.status < 300) {
              try {
                resolve(JSON.parse(resp.responseText || '{}'));
              } catch (e) {
                reject(e);
              }
            } else {
              reject(new Error(`Sync failed (${resp.status}): ${(resp.responseText || '').slice(0, 120)}`));
            }
          },
          onerror: () => reject(new Error('Network error during cloud sync')),
          ontimeout: () => reject(new Error('Cloud sync timed out'))
        });
        return;
      }
      fetch(url, {
        method: 'POST',
        headers,
        body: JSON.stringify(bodyObj)
      })
        .then(async (r) => {
          if (!r.ok) throw new Error(`Sync failed (${r.status})`);
          return r.json();
        })
        .then(resolve)
        .catch(reject);
    });
  }

  let syncDebounce = null;

  const MobileStorage = {
    DEFAULT_SETTINGS,
    async loadAll() {
      const data = gmRead(STORE_KEY, {});
      return {
        profile: data.profile || {},
        learnedFields: Array.isArray(data.learnedFields) ? data.learnedFields : [],
        settings: Object.assign({}, DEFAULT_SETTINGS, data.settings || {}),
        siteAutoFill: data.siteAutoFill || {},
        stats: Object.assign({ totalLearned: 0, totalFilled: 0, lastLearnedLabel: '', lastLearnedAt: 0 }, data.stats || {})
      };
    },
    async _saveState(next) {
      gmWrite(STORE_KEY, next);
      return next;
    },
    async saveSettings(partial) {
      const state = await this.loadAll();
      state.settings = Object.assign({}, state.settings, partial);
      await this._saveState(state);
      return state.settings;
    },
    async saveProfile(profile) {
      const state = await this.loadAll();
      state.profile = profile || {};
      await this._saveState(state);
      return state.profile;
    },
    async setSiteAutoFill(hostname, enabled) {
      const state = await this.loadAll();
      state.siteAutoFill = Object.assign({}, state.siteAutoFill, { [hostname]: !!enabled });
      await this._saveState(state);
      return state.siteAutoFill;
    },
    async learnField(descriptor, value) {
      if (value === undefined || value === null) return { learned: false };
      const strVal = typeof value === 'boolean' ? (value ? 'Yes' : 'No') : String(value).trim();
      if (!strVal) return { learned: false };
      const Matcher = window.AutoFormMatcher;
      if (Matcher.isSensitiveField(descriptor)) return { learned: false, reason: 'sensitive' };
      const sig = Matcher.buildSignature(descriptor);
      if (!sig.normalizedLabel && !sig.automationId && !sig.canonicalKey) return { learned: false };

      const state = await this.loadAll();
      const now = Date.now();
      const repeaterIdx = descriptor.sectionIndex || 0;
      if (sig.canonicalKey && repeaterIdx === 0) {
        state.profile[sig.canonicalKey] = typeof value === 'boolean' ? value : strVal;
      }

      const existingIdx = state.learnedFields.findIndex((entry) => {
        if (sig.section && entry.section !== sig.section) return false;
        if (!sig.section && entry.section) return false;
        if (sig.automationId && entry.automationId === sig.automationId && (!descriptor.domain || entry.domain === descriptor.domain)) return true;
        if (sig.normalizedLabel && entry.normalizedLabel === sig.normalizedLabel) return true;
        if (sig.canonicalKey && entry.canonicalKey === sig.canonicalKey && !sig.section) return true;
        return false;
      });

      const displayLabel = descriptor.question || descriptor.label || descriptor.ariaLabel || descriptor.placeholder || descriptor.automationId || descriptor.name || sig.canonicalKey || 'Field';
      let isNew = false;
      if (existingIdx !== -1) {
        const existing = state.learnedFields[existingIdx];
        state.learnedFields[existingIdx] = Object.assign({}, existing, {
          label: displayLabel,
          normalizedLabel: sig.normalizedLabel || existing.normalizedLabel,
          tokens: sig.tokens.length ? sig.tokens : existing.tokens,
          canonicalKey: sig.canonicalKey || existing.canonicalKey,
          automationId: sig.automationId || existing.automationId,
          fieldKind: sig.fieldKind,
          section: sig.section,
          domain: descriptor.domain || existing.domain,
          value: typeof value === 'boolean' ? value : strVal,
          updatedAt: now,
          learnCount: (existing.learnCount || 1) + 1
        });
      } else {
        isNew = true;
        state.learnedFields.unshift({
          id: 'lf_' + now + '_' + Math.random().toString(36).slice(2, 7),
          label: displayLabel,
          normalizedLabel: sig.normalizedLabel,
          tokens: sig.tokens,
          canonicalKey: sig.canonicalKey,
          automationId: sig.automationId,
          fieldKind: sig.fieldKind,
          section: sig.section,
          domain: descriptor.domain || '',
          value: typeof value === 'boolean' ? value : strVal,
          createdAt: now,
          updatedAt: now,
          learnCount: 1,
          useCount: 0
        });
      }
      state.stats.totalLearned = isNew ? (state.stats.totalLearned || 0) + 1 : state.stats.totalLearned;
      state.stats.lastLearnedLabel = displayLabel;
      state.stats.lastLearnedAt = now;
      await this._saveState(state);

      if (state.settings.autoSync && state.settings.syncUrl) {
        clearTimeout(syncDebounce);
        syncDebounce = setTimeout(() => {
          this.syncWithCloud().catch(() => {});
        }, 2500);
      }
      return { learned: true, isNew, label: displayLabel };
    },
    async recordFillStats(count, usedEntryIds) {
      if (!count) return;
      const state = await this.loadAll();
      const idSet = new Set(usedEntryIds || []);
      state.learnedFields = state.learnedFields.map((e) =>
        idSet.has(e.id) ? Object.assign({}, e, { useCount: (e.useCount || 0) + 1, lastUsedAt: Date.now() }) : e
      );
      state.stats.totalFilled = (state.stats.totalFilled || 0) + count;
      await this._saveState(state);
    },
    async deleteLearnedField(id) {
      const state = await this.loadAll();
      state.learnedFields = state.learnedFields.filter((e) => e.id !== id);
      await this._saveState(state);
      return state.learnedFields;
    },
    async syncWithCloud({ replace = false } = {}) {
      const state = await this.loadAll();
      const baseUrl = (state.settings.syncUrl || '').trim().replace(/\/+$/, '');
      if (!baseUrl) throw new Error('Set Job Hunter Sync URL first.');
      const headers = { 'Content-Type': 'application/json' };
      if (state.settings.syncPin) headers['X-App-Pin'] = state.settings.syncPin.trim();
      const data = await httpPostJson(`${baseUrl}/api/autoform-memory/sync`, headers, {
        profile: state.profile,
        learnedFields: state.learnedFields,
        replace: !!replace
      });
      state.profile = data.profile || state.profile;
      if (Array.isArray(data.learnedFields)) state.learnedFields = data.learnedFields;
      state.settings.lastSyncedAt = Date.now();
      await this._saveState(state);
      return {
        profileCount: Object.keys(state.profile).length,
        learnedCount: state.learnedFields.length
      };
    }
  };
  window.AutoFormStorage = MobileStorage;


  // ---------------- Mobile Runtime + In-Page Sync/Memory Drawer ----------------
  const Matcher = window.AutoFormMatcher;
  const Storage = window.AutoFormStorage;
  const DOM = window.AutoFormDOM;

  let settings = Object.assign({}, Storage.DEFAULT_SETTINGS);
  let isProgrammaticFill = false;
  let lastOpenedCombobox = null;
  let lastOpenedComboboxAt = 0;
  let toastTimer = null;
  const inputDebounceTimers = new WeakMap();
  const recentlyAutoFilled = new WeakMap();

  function escHtml(s) {
    return String(s || '').replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
  }

  function ensureHud() {
    if (window !== window.top || !settings.showFloatingHud) return null;
    let hud = document.getElementById('autoform-ai-hud');
    if (hud) return hud;

    hud = document.createElement('div');
    hud.id = 'autoform-ai-hud';
    hud.style.cssText = 'position:fixed;bottom:14px;right:12px;z-index:2147483647;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-size:12px;color:#fff;display:flex;flex-direction:column;align-items:flex-end;gap:6px;pointer-events:none;';
    hud.innerHTML = `
      <div id="autoform-toast" style="display:none;pointer-events:auto;background:rgba(15,23,42,0.95);color:#e2e8f0;padding:7px 12px;border-radius:10px;border:1px solid rgba(99,102,241,0.5);box-shadow:0 8px 24px rgba(0,0,0,0.3);max-width:260px;"></div>
      <div id="autoform-pill" style="pointer-events:auto;display:flex;align-items:center;gap:5px;background:linear-gradient(135deg,#4f46e5,#7c3aed);padding:6px 9px;border-radius:999px;box-shadow:0 8px 24px rgba(79,70,229,0.4);border:1px solid rgba(255,255,255,0.22);">
        <button id="autoform-fill-btn" type="button" style="all:unset;cursor:pointer;font-weight:700;color:#fff;padding:3px 8px;border-radius:999px;background:rgba(255,255,255,0.16);">⚡ <span id="autoform-fill-label">Fill</span></button>
        <button id="autoform-learn-btn" type="button" style="all:unset;cursor:pointer;font-weight:700;padding:3px 7px;border-radius:999px;background:rgba(16,185,129,0.25);color:#d1fae5;border:1px solid rgba(16,185,129,0.5);">🧠</button>
        <button id="autoform-menu-btn" type="button" style="all:unset;cursor:pointer;font-weight:700;padding:3px 7px;border-radius:999px;background:rgba(255,255,255,0.14);color:#fff;">⚙️</button>
      </div>
    `;
    document.documentElement.appendChild(hud);

    hud.querySelector('#autoform-fill-btn').addEventListener('click', (e) => {
      e.stopPropagation();
      runAutoFill({ manual: true });
    });
    hud.querySelector('#autoform-learn-btn').addEventListener('click', async (e) => {
      e.stopPropagation();
      settings = await Storage.saveSettings({ autoLearn: !settings.autoLearn });
      updateHudState();
      showToast(settings.autoLearn ? '🧠 Self-Learning ON' : '⏸ Self-Learning paused');
    });
    hud.querySelector('#autoform-menu-btn').addEventListener('click', (e) => {
      e.stopPropagation();
      openMobileDrawer();
    });
    updateHudState();
    return hud;
  }

  function updateHudState() {
    const hud = document.getElementById('autoform-ai-hud');
    if (!hud) return;
    const btn = hud.querySelector('#autoform-learn-btn');
    if (!btn) return;
    if (settings.autoLearn) {
      btn.textContent = '🧠 ON';
      btn.style.background = 'rgba(16,185,129,0.25)';
      btn.style.color = '#d1fae5';
    } else {
      btn.textContent = '⏸ OFF';
      btn.style.background = 'rgba(255,255,255,0.14)';
      btn.style.color = '#e2e8f0';
    }
  }

  function showToast(msg, ms = 2400) {
    if (window !== window.top) return;
    const hud = ensureHud();
    if (!hud) return;
    hud.style.display = 'flex';
    const t = hud.querySelector('#autoform-toast');
    if (!t) return;
    t.textContent = msg;
    t.style.display = 'block';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.style.display = 'none'; }, ms);
  }

  async function openMobileDrawer() {
    let modal = document.getElementById('autoform-mobile-modal');
    if (modal) modal.remove();
    const state = await Storage.loadAll();

    modal = document.createElement('div');
    modal.id = 'autoform-mobile-modal';
    modal.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:rgba(2,6,23,0.75);display:flex;align-items:flex-end;justify-content:center;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;';
    modal.innerHTML = `
      <div style="width:100%;max-width:480px;max-height:85vh;overflow-y:auto;background:#0f172a;color:#f8fafc;border-top-left-radius:16px;border-top-right-radius:16px;border:1px solid #334155;padding:16px;box-sizing:border-box;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
          <strong style="font-size:15px;">⚡ AutoForm AI (${state.learnedFields.length} Q&As)</strong>
          <button id="af-close" type="button" style="all:unset;cursor:pointer;font-size:18px;padding:4px 8px;color:#94a3b8;">✕</button>
        </div>

        <div style="background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px;margin-bottom:12px;">
          <div style="font-weight:700;font-size:13px;margin-bottom:6px;">☁️ Cloud Sync (with Desktop / Job Hunter)</div>
          <input id="af-sync-url" type="url" placeholder="https://your-job-hunter.onrender.com" value="${escHtml(state.settings.syncUrl || '')}" style="width:100%;box-sizing:border-box;padding:8px 10px;margin-bottom:8px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:13px;" />
          <input id="af-sync-pin" type="password" placeholder="APP_PIN" value="${escHtml(state.settings.syncPin || '')}" style="width:100%;box-sizing:border-box;padding:8px 10px;margin-bottom:8px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:13px;" />
          <div style="display:flex;gap:8px;">
            <button id="af-sync-btn" type="button" style="flex:1;padding:9px;border:none;border-radius:8px;background:linear-gradient(135deg,#4f46e5,#7c3aed);color:#fff;font-weight:700;cursor:pointer;">☁️ Save & Sync Now</button>
            <button id="af-capture-btn" type="button" style="padding:9px 12px;border:1px solid #334155;border-radius:8px;background:#0f172a;color:#e2e8f0;font-weight:600;cursor:pointer;">🧠 Capture Page</button>
          </div>
          <div id="af-sync-msg" style="font-size:11px;color:#94a3b8;margin-top:6px;">${state.settings.lastSyncedAt ? 'Last synced: ' + new Date(state.settings.lastSyncedAt).toLocaleString() : 'Not synced yet'}</div>
        </div>

        <label style="display:flex;align-items:center;justify-content:space-between;background:#1e293b;border:1px solid #334155;border-radius:10px;padding:10px 12px;margin-bottom:12px;font-size:13px;">
          <span>Auto-fill this site on page load</span>
          <input id="af-site-auto" type="checkbox" ${state.siteAutoFill[window.location.hostname] ? 'checked' : ''} style="width:18px;height:18px;" />
        </label>

        <div style="font-weight:700;font-size:13px;margin-bottom:6px;">Learned Answers</div>
        <div id="af-mem-list" style="display:flex;flex-direction:column;gap:6px;max-height:220px;overflow-y:auto;"></div>
      </div>
    `;
    document.documentElement.appendChild(modal);

    const renderList = (items) => {
      const box = modal.querySelector('#af-mem-list');
      if (!items.length) {
        box.innerHTML = '<div style="color:#94a3b8;font-size:12px;padding:8px 0;">No learned answers yet. Sync from desktop or fill a form!</div>';
        return;
      }
      box.innerHTML = items.slice(0, 40).map((it) => `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;background:#1e293b;border:1px solid #334155;border-radius:8px;padding:7px 10px;">
          <div style="min-width:0;flex:1;">
            <div style="font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(it.label)}</div>
            <div style="font-size:11px;color:#34d399;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(it.value)}</div>
          </div>
          <button data-del-id="${escHtml(it.id)}" type="button" style="all:unset;cursor:pointer;color:#fca5a5;font-size:12px;padding:4px 6px;">🗑</button>
        </div>
      `).join('');
      box.querySelectorAll('[data-del-id]').forEach((b) => {
        b.addEventListener('click', async () => {
          const next = await Storage.deleteLearnedField(b.getAttribute('data-del-id'));
          renderList(next);
        });
      });
    };
    renderList(state.learnedFields);

    modal.querySelector('#af-close').addEventListener('click', () => modal.remove());
    modal.addEventListener('click', (e) => { if (e.target === modal) modal.remove(); });
    modal.querySelector('#af-site-auto').addEventListener('change', async (e) => {
      await Storage.setSiteAutoFill(window.location.hostname, e.target.checked);
    });
    modal.querySelector('#af-capture-btn').addEventListener('click', async () => {
      await sweepFilledFields();
      const s = await Storage.loadAll();
      renderList(s.learnedFields);
      showToast('🧠 Captured filled fields');
    });
    modal.querySelector('#af-sync-btn').addEventListener('click', async () => {
      const syncUrl = modal.querySelector('#af-sync-url').value.trim().replace(/\/+$/, '');
      const syncPin = modal.querySelector('#af-sync-pin').value.trim();
      const msgEl = modal.querySelector('#af-sync-msg');
      settings = await Storage.saveSettings({ syncUrl, syncPin });
      if (!syncUrl) {
        msgEl.textContent = 'Cleared sync URL.';
        return;
      }
      msgEl.textContent = 'Syncing...';
      try {
        const res = await Storage.syncWithCloud();
        const s = await Storage.loadAll();
        renderList(s.learnedFields);
        msgEl.textContent = `Synced ${res.learnedCount} Q&As & ${res.profileCount} profile fields!`;
        scanAndCountMatches();
      } catch (err) {
        msgEl.textContent = err.message;
      }
    });
  }

  async function scanAndCountMatches() {
    const state = await Storage.loadAll();
    settings = state.settings;
    const fields = DOM.scanFormFields();
    let matchCount = 0;
    for (const desc of fields) {
      if (Matcher.findBestMatch(desc, state.profile, state.learnedFields)) matchCount++;
    }
    if (window === window.top) {
      const hud = document.getElementById('autoform-ai-hud');
      if (!fields.length) {
        if (hud) hud.style.display = 'none';
      } else {
        const h = ensureHud();
        if (h) {
          h.style.display = 'flex';
          const lbl = h.querySelector('#autoform-fill-label');
          if (lbl) lbl.textContent = matchCount > 0 ? `Fill (${matchCount})` : 'Fill';
        }
      }
    }
    return { totalFields: fields.length, matchCount };
  }

  async function runAutoFill({ manual = false } = {}) {
    if (isProgrammaticFill) return;
    isProgrammaticFill = true;
    let filledCount = 0;
    const usedIds = [];
    let totalFields = 0;
    try {
      const state = await Storage.loadAll();
      settings = state.settings;
      const fields = DOM.scanFormFields();
      totalFields = fields.length;
      const ordered = fields.slice().sort((a, b) => (a.fieldKind === 'combobox' ? 1 : 0) - (b.fieldKind === 'combobox' ? 1 : 0));
      for (const desc of ordered) {
        const match = Matcher.findBestMatch(desc, state.profile, state.learnedFields);
        if (!match) continue;
        recentlyAutoFilled.set(desc.element, Date.now());
        const ok = await DOM.fillField(desc, match.value, {
          fillEmptyOnly: manual ? false : settings.fillEmptyOnly,
          workdayDelayMs: settings.workdayDelayMs
        });
        if (ok) {
          filledCount++;
          if (match.entryId) usedIds.push(match.entryId);
        }
      }
      if (filledCount > 0) {
        await Storage.recordFillStats(filledCount, usedIds);
        showToast(`⚡ Filled ${filledCount} of ${totalFields} fields`);
      } else if (manual) {
        showToast(totalFields ? 'No learned answers yet — fill once to teach me!' : 'No form fields here');
      }
    } finally {
      setTimeout(() => { isProgrammaticFill = false; }, 250);
    }
  }

  function wasRecentlyAutoFilled(el) {
    if (isProgrammaticFill) return true;
    const ts = recentlyAutoFilled.get(el);
    return ts && Date.now() - ts < 900;
  }

  async function learnElementNow(el, customDescriptor) {
    if (!settings.autoLearn || wasRecentlyAutoFilled(el)) return;
    const desc = customDescriptor || DOM.getFieldDescriptor(el);
    if (Matcher.isSensitiveField(desc)) return;
    const val = DOM.extractValueForLearning(el, desc);
    if (val === null || val === undefined || String(val).trim() === '') return;
    const res = await Storage.learnField(desc, val);
    if (res.learned) {
      showToast(`🧠 Learned: ${res.label}`, 1800);
      scanAndCountMatches();
    }
  }

  function scheduleLearn(el) {
    if (!settings.autoLearn || wasRecentlyAutoFilled(el)) return;
    const prev = inputDebounceTimers.get(el);
    if (prev) clearTimeout(prev);
    inputDebounceTimers.set(el, setTimeout(() => learnElementNow(el), 550));
  }

  async function sweepFilledFields() {
    if (!settings.autoLearn || isProgrammaticFill) return;
    const fields = DOM.scanFormFields();
    for (const desc of fields) {
      if (wasRecentlyAutoFilled(desc.element)) continue;
      if (desc.fieldKind === 'radio') {
        const checked = desc.element.querySelector('input[type="radio"]:checked, [role="radio"][aria-checked="true"]') ||
          (desc.name && document.querySelector(`input[type="radio"][name="${CSS.escape(desc.name)}"]:checked`));
        if (checked) {
          const rDesc = DOM.getRadioGroupDescriptor(checked);
          const val = DOM.extractValueForLearning(checked, rDesc);
          if (val) await Storage.learnField(rDesc, val);
        }
        continue;
      }
      const val = DOM.extractValueForLearning(desc.element, desc);
      if (val && desc.fieldKind !== 'checkbox') await Storage.learnField(desc, val);
    }
  }

  function attachListeners() {
    document.addEventListener('input', (e) => {
      const t = e.target;
      if (!t || !(t instanceof HTMLElement) || t.closest('#autoform-ai-hud') || t.closest('#autoform-mobile-modal')) return;
      if ((t.tagName === 'INPUT' && t.type !== 'radio' && t.type !== 'checkbox') || t.tagName === 'TEXTAREA') scheduleLearn(t);
    }, true);

    document.addEventListener('change', (e) => {
      const t = e.target;
      if (!t || !(t instanceof HTMLElement) || t.closest('#autoform-ai-hud') || t.closest('#autoform-mobile-modal')) return;
      if (t.tagName === 'INPUT' && t.type === 'radio') {
        learnElementNow(t, DOM.getRadioGroupDescriptor(t));
        return;
      }
      if (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT') {
        const prev = inputDebounceTimers.get(t);
        if (prev) clearTimeout(prev);
        learnElementNow(t);
      }
    }, true);

    document.addEventListener('click', (e) => {
      const t = e.target;
      if (!t || !(t instanceof HTMLElement) || t.closest('#autoform-ai-hud') || t.closest('#autoform-mobile-modal')) return;
      const combo = t.closest('button[aria-haspopup="listbox"], [role="combobox"], [data-uxi-widget-type="selectinput"]');
      if (combo) { lastOpenedCombobox = combo; lastOpenedComboboxAt = Date.now(); return; }
      const opt = t.closest('[role="option"], [data-automation-id="promptOption"], [data-automation-id="menuItem"]');
      if (opt && lastOpenedCombobox && Date.now() - lastOpenedComboboxAt < 30000) {
        const txt = DOM.cleanLabelText(opt.textContent);
        if (txt && settings.autoLearn && !wasRecentlyAutoFilled(lastOpenedCombobox)) {
          const desc = DOM.getFieldDescriptor(lastOpenedCombobox);
          if (!Matcher.isSensitiveField(desc)) Storage.learnField(desc, txt);
        }
        return;
      }
      const ariaRadio = t.closest('[role="radio"]');
      if (ariaRadio) { setTimeout(() => learnElementNow(ariaRadio, DOM.getRadioGroupDescriptor(ariaRadio)), 50); return; }
      const ariaCheck = t.closest('[role="checkbox"]');
      if (ariaCheck) { setTimeout(() => learnElementNow(ariaCheck), 50); return; }
      if (t.closest('button[type="submit"], input[type="submit"], [data-automation-id="bottom-navigation-next-button"], [data-automation-id="pageFooterNextButton"]')) {
        sweepFilledFields();
      }
    }, true);
  }

  let rescanTimer = null;
  function setupObserver() {
    if (!document.body) return;
    new MutationObserver(() => {
      clearTimeout(rescanTimer);
      rescanTimer = setTimeout(async () => {
        const res = await scanAndCountMatches();
        const state = await Storage.loadAll();
        if (state.siteAutoFill[window.location.hostname] && res.matchCount > 0 && !isProgrammaticFill) {
          runAutoFill({ manual: false });
        }
      }, 650);
    }).observe(document.body, { childList: true, subtree: true });
  }

  async function init() {
    const state = await Storage.loadAll();
    settings = state.settings;
    if (settings.autoSync && settings.syncUrl) {
      Storage.syncWithCloud().catch(() => {});
    }
    attachListeners();
    setupObserver();
    if (typeof GM_registerMenuCommand === 'function') {
      GM_registerMenuCommand('⚡ Auto-Fill Page', () => runAutoFill({ manual: true }));
      GM_registerMenuCommand('⚙️ AutoForm Memory & Cloud Sync', () => openMobileDrawer());
    }
    const res = await scanAndCountMatches();
    if (state.siteAutoFill[window.location.hostname] && res.matchCount > 0) {
      await runAutoFill({ manual: false });
    }
  }

  init();
})();
