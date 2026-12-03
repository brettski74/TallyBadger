/** Who created and last updated an audited record (#335); `*_via` is the API key name, null for a Session. */
export interface AuditFields {
  created_by?: string;
  created_via?: string | null;
  created_at?: string | null;
  updated_by?: string;
  updated_via?: string | null;
  updated_at?: string | null;
}
