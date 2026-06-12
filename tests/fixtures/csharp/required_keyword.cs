namespace Billing.Models;

public class Customer
{
    public required string Id { get; set; }
    public required string Name { get; set; }
    public string? Email { get; set; }
    public int AccountBalance { get; set; }
}
