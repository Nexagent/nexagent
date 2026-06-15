namespace Billing.Models;

public class Payment
{
    public Guid Id { get; set; }
    public string? Notes { get; set; }
    public decimal Amount { get; set; }
    public string? Reference { get; set; }
}
