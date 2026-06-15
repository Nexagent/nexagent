namespace Billing.Models;

public record InvoiceRecord(Guid Id, string BillTo, decimal Amount);
