
import { MASK_FOR_CLASS, PREFIX_FOR_CLASS, type AddressClass } from "./api";

export interface ValidationResult {
  isValid: boolean;
  error?: string;
  cleanedValue?: string;
}

export function addressClassOf(ip: string): AddressClass {
  const first = Number(ip.split(".")[0]);
  if (first >= 1 && first <= 126) return "A";
  if (first >= 128 && first <= 191) return "B";
  if (first >= 192 && first <= 223) return "C";
  return "C";
}

export function classfulMaskFor(ip: string): string {
  return MASK_FOR_CLASS[addressClassOf(ip)];
}

export function isUnassignedIp(value: string): boolean {
  const trimmed = value.trim().toLowerCase();
  return !trimmed || trimmed === "unassigned" || trimmed === "no ip";
}

export function validateIpMaskPair(ip: string, mask: string): ValidationResult {
  const cleanedIp = ip.trim();
  const cleanedMask = mask.trim();
  if (isUnassignedIp(cleanedIp)) return { isValid: true, cleanedValue: cleanedMask };
  if (!validateIPv4(cleanedIp, "IP Address").isValid) {
    return { isValid: true, cleanedValue: cleanedMask };
  }
  if (!validateSubnetMask(cleanedMask).isValid) {
    return { isValid: true, cleanedValue: cleanedMask };
  }
  const addressClass = addressClassOf(cleanedIp);
  const expected = MASK_FOR_CLASS[addressClass];
  if (cleanedMask !== expected) {
    return {
      isValid: false,
      error: `Incorrect Subnet Mask: ${cleanedIp} is a class ${addressClass} address, so its mask must be ${expected} (/${PREFIX_FOR_CLASS[addressClass]}), not ${cleanedMask}. Please rewrite.`,
    };
  }
  return { isValid: true, cleanedValue: cleanedMask };
}

export function validateIPv4(
  value: string,
  fieldName = 'IP Address',
  allowUnassigned = false
): ValidationResult {
  const trimmed = value.trim();

  if (!trimmed) {
    if (allowUnassigned) {
      return { isValid: true, cleanedValue: '' };
    }
    return {
      isValid: false,
      error: `Incorrect ${fieldName}: Value cannot be empty. Please rewrite with a valid IPv4 (e.g. 192.168.1.1).`,
    };
  }

  if (allowUnassigned && (trimmed.toLowerCase() === 'unassigned' || trimmed.toLowerCase() === 'no ip')) {
    return { isValid: true, cleanedValue: 'unassigned' };
  }

  if (!/^[\d.]+$/.test(trimmed)) {
    return {
      isValid: false,
      error: `Incorrect ${fieldName}: Contains invalid characters. Only numbers and dots are allowed. Please rewrite.`,
    };
  }

  const octets = trimmed.split('.');

  if (octets.length !== 4) {
    return {
      isValid: false,
      error: `Incorrect ${fieldName}: Must have exactly 4 octets separated by dots (e.g. 192.168.1.1). Got "${trimmed}". Please rewrite.`,
    };
  }

  for (let i = 0; i < 4; i++) {
    const octetStr = octets[i];
    if (octetStr === '') {
      return {
        isValid: false,
        error: `Incorrect ${fieldName}: Octet ${i + 1} is empty. Format must be X.X.X.X. Please rewrite.`,
      };
    }

    if (octetStr.length > 1 && octetStr.startsWith('0')) {
      return {
        isValid: false,
        error: `Incorrect ${fieldName}: Octet "${octetStr}" has an invalid leading zero. Please rewrite.`,
      };
    }

    const num = Number(octetStr);
    if (isNaN(num) || num < 0 || num > 255) {
      return {
        isValid: false,
        error: `Incorrect ${fieldName}: Octet ${i + 1} (${octetStr}) is out of range. Must be between 0 and 255. Please rewrite.`,
      };
    }
  }

  return { isValid: true, cleanedValue: trimmed };
}

const VALID_SUBNET_MASKS = new Set([
  '255.255.255.255',
  '255.255.255.254',
  '255.255.255.252',
  '255.255.255.248',
  '255.255.255.240',
  '255.255.255.224',
  '255.255.255.192',
  '255.255.255.128',
  '255.255.255.0',
  '255.255.254.0',
  '255.255.252.0',
  '255.255.248.0',
  '255.255.240.0',
  '255.255.224.0',
  '255.255.192.0',
  '255.255.128.0',
  '255.255.0.0',
  '255.254.0.0',
  '255.252.0.0',
  '255.248.0.0',
  '255.240.0.0',
  '255.224.0.0',
  '255.192.0.0',
  '255.128.0.0',
  '255.0.0.0',
  '254.0.0.0',
  '252.0.0.0',
  '248.0.0.0',
  '240.0.0.0',
  '224.0.0.0',
  '192.0.0.0',
  '128.0.0.0',
  '0.0.0.0',
]);

export function validateSubnetMask(value: string): ValidationResult {
  const trimmed = value.trim();

  if (!trimmed) {
    return {
      isValid: false,
      error: 'Incorrect Subnet Mask: Cannot be empty. Common: 255.255.255.0 (/24). Please rewrite.',
    };
  }

  const basicCheck = validateIPv4(trimmed, 'Subnet Mask');
  if (!basicCheck.isValid) {
    return {
      isValid: false,
      error: `Incorrect Subnet Mask: Invalid format. Must be contiguous mask like 255.255.255.0. Please rewrite.`,
    };
  }

  if (!VALID_SUBNET_MASKS.has(trimmed)) {
    return {
      isValid: false,
      error: `Incorrect Subnet Mask: "${trimmed}" is not a valid contiguous mask. Valid examples: 255.255.255.0, 255.255.0.0, 255.0.0.0. Please rewrite.`,
    };
  }

  return { isValid: true, cleanedValue: trimmed };
}

export function validateDefaultGateway(
  value: string,
  allowUnassigned = false
): ValidationResult {
  const trimmed = value.trim();

  if (!trimmed) {
    if (allowUnassigned) {
      return { isValid: true, cleanedValue: '' };
    }
    return {
      isValid: false,
      error: 'Incorrect Default Gateway: Cannot be empty. Use 0.0.0.0 if unassigned. Please rewrite.',
    };
  }

  const basicCheck = validateIPv4(trimmed, 'Default Gateway');
  if (!basicCheck.isValid) {
    return {
      isValid: false,
      error: `Incorrect Default Gateway: "${trimmed}" is not a valid IPv4. Example: 192.168.1.254 or 0.0.0.0. Please rewrite.`,
    };
  }

  return { isValid: true, cleanedValue: trimmed };
}
