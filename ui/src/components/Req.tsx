/** A red asterisk after a label: the field is mandatory. Hover it, or tab to it, to read so. */
export default function Req() {
  return <span className="req" tabIndex={0} data-tip="Mandatory" aria-label="Mandatory">*</span>;
}
