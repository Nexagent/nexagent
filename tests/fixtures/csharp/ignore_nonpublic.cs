namespace Billing.Internal;

// Should be ignored - not public
class InternalHelper
{
    public string Name { get; set; }
}

// Should be ignored - static class
public static class Constants
{
    public const string Version = "1.0";
}

public class PublicDto
{
    public string Name { get; set; }

    // Private property - should be ignored
    private string InternalId { get; set; }
}
