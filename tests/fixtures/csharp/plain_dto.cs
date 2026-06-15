namespace Billing.Models;

public class Invoice
{
    public Guid Id { get; set; }
    public string BillTo { get; set; }
    public decimal Amount { get; set; }
    public DateTime DueDate { get; set; }
}
